"""Refuse oversized uploads before the request body is read.

The multipart parser writes the whole body to temporary disk before authentication runs, so a
size check inside the endpoint comes too late: an anonymous caller could fill the disk. This
checks the declared Content-Length for upload routes. The HTTP server delivers no more bytes than
declared, so the header is enough. Chunked uploads without a length are refused.
"""

import json

from starlette.types import ASGIApp, Receive, Scope, Send

OVERHEAD = 256 * 1024  # multipart framing and the small form fields


class UploadSizeLimit:
    def __init__(self, app: ASGIApp, max_file_bytes: int) -> None:
        self.app = app
        self.limit = max_file_bytes + OVERHEAD

    @staticmethod
    def _is_upload(scope: Scope) -> bool:
        path: str = scope["path"]
        return scope["method"] == "POST" and (
            path.endswith("/documents/upload") or path.endswith("/versions")
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._is_upload(scope):
            await self.app(scope, receive, send)
            return
        length = dict(scope["headers"]).get(b"content-length")
        problem: tuple[int, str, str] | None = None
        if length is None:
            problem = (411, "length_required", "Uploads must declare their size.")
        elif not length.isdigit() or int(length) > self.limit:
            mb = (self.limit - OVERHEAD) // (1024 * 1024)
            problem = (413, "file_too_large", f"Files are limited to {mb} MB.")
        if problem is None:
            await self.app(scope, receive, send)
            return
        status, code, detail = problem
        body = json.dumps(
            {
                "type": f"https://atlas.example/problems/{code}",
                "title": "Upload refused",
                "status": status,
                "code": code,
                "detail": detail,
            }
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/problem+json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"connection", b"close"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
