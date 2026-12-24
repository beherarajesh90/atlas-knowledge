"""Turn stored file bytes into sections, either in this process or through the parser service.

Errors keep their meaning across the boundary. A file the parser rejects (`ParseError`) is a
permanent failure and comes back unchanged. A parser that cannot be reached raises
`ParserUnavailable`, which the worker treats like any other infrastructure failure and retries. A
parser that timed out or crashed on this file is asked again twice, then the file fails with
`parser_failed`.
"""

from urllib.parse import quote

import httpx

from atlas.config import Settings
from atlas.ingestion.parsers import ParseError, Section, parse

CRASH_RETRIES = 2
_TRANSIENT = {"parser_timeout", "parser_crashed"}


class ParserUnavailable(Exception):
    """The parser service could not be reached or answered nonsense. Worth trying again later."""


async def parse_document(
    settings: Settings,
    mime: str,
    data: bytes,
    filename: str | None,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[Section]:
    if settings.parser_mode == "inprocess":
        return parse(mime, data, filename)

    headers = {"X-Atlas-Mime": mime, "X-Atlas-Filename": quote(filename or "", safe="")}
    own = client is None
    http = client or httpx.AsyncClient(
        base_url=settings.parser_url,
        timeout=httpx.Timeout(settings.parser_request_seconds, connect=5.0),
        trust_env=False,
    )
    try:
        for _ in range(1 + CRASH_RETRIES):
            try:
                resp = await http.post("/parse", content=data, headers=headers)
            except httpx.TransportError as exc:
                raise ParserUnavailable(type(exc).__name__) from exc
            try:
                body = resp.json()
            except ValueError as exc:
                raise ParserUnavailable("bad_response") from exc
            if resp.status_code == 200 and isinstance(body.get("sections"), list):
                return [
                    Section(s["text"], s.get("heading"), s.get("page")) for s in body["sections"]
                ]
            error = body.get("error") or {}
            code = str(error.get("code", ""))
            if resp.status_code == 422 and code:
                raise ParseError(code, str(error.get("message", "The file could not be read.")))
            if code not in _TRANSIENT:
                raise ParserUnavailable(f"status_{resp.status_code}")
        raise ParseError(
            "parser_failed", "The file could not be read. It may be damaged or too complex."
        )
    finally:
        if own:
            await http.aclose()
