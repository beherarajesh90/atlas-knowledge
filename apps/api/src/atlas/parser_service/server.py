"""A small HTTP server in front of the one-file-per-process parser.

POST /parse   headers X-Atlas-Mime and X-Atlas-Filename (percent-encoded), body = file bytes.
              200 {"sections": [...]}, 422 {"error": {code, message}} for a file that cannot be
              read (permanent), 502 {"error": {"code": "parser_timeout" | "parser_crashed"}}.
GET  /health  200 when the server is up.

The server keeps no state between files. It never logs file names or content.
"""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import atlas

MAX_BODY_BYTES = 32 * 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024 * 1024
WALL_SECONDS = 25.0
CHILD_COMMAND = [sys.executable, "-m", "atlas.parser_service.child"]


def run_child(
    mime: str,
    filename: str,
    data: bytes,
    *,
    command: list[str] | None = None,
    wall_seconds: float = WALL_SECONDS,
    memory_mb: int | None = None,
    cpu_seconds: int | None = None,
) -> tuple[int, dict[str, Any]]:
    """Parse one file in its own process. Returns the HTTP status and the JSON body to send."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        # The package may be installed or only on the path (tests), so say where it is.
        "PYTHONPATH": str(Path(atlas.__file__).resolve().parent.parent),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if memory_mb is not None:
        env["ATLAS_PARSER_MEMORY_MB"] = str(memory_mb)
    if cpu_seconds is not None:
        env["ATLAS_PARSER_CPU_SECONDS"] = str(cpu_seconds)
    payload = json.dumps({"mime": mime, "filename": filename}).encode() + b"\n" + data
    proc = subprocess.Popen(  # noqa: S603
        command or CHILD_COMMAND,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        close_fds=True,
    )
    try:
        out, err = proc.communicate(payload, timeout=wall_seconds)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return 502, {"error": {"code": "parser_timeout", "message": "The parser took too long."}}
    except BrokenPipeError:
        # The child died before reading everything, which is a crash like any other.
        proc.kill()
        proc.communicate()
        return 502, {"error": {"code": "parser_crashed", "message": "The parser stopped."}}
    if proc.returncode != 0 or not out or len(out) > MAX_OUTPUT_BYTES:
        # stderr can quote the file, so only its last line goes to the log, and never to the caller.
        tail = err.decode(errors="replace").strip().splitlines()[-1:] or [""]
        print(f"parser child failed code={proc.returncode} last={tail[0][:200]!r}", file=sys.stderr)
        return 502, {"error": {"code": "parser_crashed", "message": "The parser stopped."}}
    try:
        body = json.loads(out)
    except ValueError:
        return 502, {"error": {"code": "parser_crashed", "message": "The parser stopped."}}
    return (422 if "error" in body else 200), body


class Handler(BaseHTTPRequestHandler):
    server_version = "AtlasParser"
    timeout = 30  # a client that stalls mid-upload is dropped
    slots = threading.BoundedSemaphore(int(os.environ.get("ATLAS_PARSER_CONCURRENCY", "2")))

    def _send(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send(200, {"status": "ok"})
        else:
            self._send(404, {"error": {"code": "not_found", "message": "Not found."}})

    def do_POST(self) -> None:
        if self.path != "/parse":
            self._send(404, {"error": {"code": "not_found", "message": "Not found."}})
            return
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MAX_BODY_BYTES:
            self._send(413, {"error": {"code": "file_too_large", "message": "Too large."}})
            return
        mime = self.headers.get("X-Atlas-Mime", "")
        if not mime:
            self._send(400, {"error": {"code": "bad_request", "message": "Missing mime type."}})
            return
        filename = unquote(self.headers.get("X-Atlas-Filename", ""))
        data = self.rfile.read(int(length))
        with self.slots:
            status, body = run_child(mime, filename, data)
        self._send(status, body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return None  # request lines can carry names; the status goes to the caller instead


def main() -> None:
    port = int(os.environ.get("ATLAS_PARSER_PORT", "8090"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)  # noqa: S104
    print(f"parser listening on {port}", file=sys.stderr, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
