"""One file, one process. Reads a header line and the file bytes from stdin, writes JSON to stdout.

The header's `op` is "text" (the cheap first pass), "ocr" (recognise the listed pages),
"pictures" (find the pictures a vision model may describe) or "tables" (the rows of a
spreadsheet, for the source viewer).

The process exists for a single file and is gone afterwards, so nothing one customer's file does
(a leaked allocation, a poisoned module global) can reach the next file. Memory, CPU time and file
writes are limited before any parsing library is imported.
"""

import json
import os
import sys
from typing import Any

DEFAULT_MEMORY_MB = 1024
DEFAULT_CPU_SECONDS = 20


def apply_limits(memory_mb: int, cpu_seconds: int) -> bool:
    """Limit this process. Returns False where the platform has no such limits (Windows)."""
    if sys.platform == "win32":
        return False
    import resource

    memory = memory_mb * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))  # no writing files, pipes are unaffected
    return True


def main() -> int:
    apply_limits(
        int(os.environ.get("ATLAS_PARSER_MEMORY_MB", DEFAULT_MEMORY_MB)),
        int(os.environ.get("ATLAS_PARSER_CPU_SECONDS", DEFAULT_CPU_SECONDS)),
    )
    stdin = sys.stdin.buffer
    header = json.loads(stdin.readline())
    data = stdin.read()

    import base64

    from atlas.ingestion.parsers import ParseError, pictures_of, read_scans, text_pass
    from atlas.ingestion.parsers.base import Section
    from atlas.ingestion.parsers.tables import tables_of

    def encode(sections: list[Section]) -> list[dict[str, Any]]:
        return [
            {"text": s.text, "heading": s.heading, "page": s.page, "extraction": s.extraction}
            for s in sections
        ]

    out: dict[str, Any]
    try:
        if header.get("op") == "pictures":
            found, notes = pictures_of(header["mime"], data)
            out = {
                "pictures": [
                    {"page": p.page, "png": base64.b64encode(p.png).decode("ascii")} for p in found
                ],
                "notes": notes,
            }
        elif header.get("op") == "tables":
            out = {"tables": tables_of(header["mime"], data)}
        elif header.get("op") == "ocr":
            sections, notes = read_scans(header["mime"], data, list(header["pages"]))
            out = {"sections": encode(sections), "notes": notes}
        else:
            first = text_pass(header["mime"], data, header.get("filename"))
            out = {
                "sections": encode(first.sections),
                "ocr_pages": first.ocr_pages,
                "notes": first.notes,
            }
    except ParseError as exc:
        out = {"error": {"code": exc.code, "message": exc.message}}
    sys.stdout.buffer.write(json.dumps(out).encode())
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
