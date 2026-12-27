"""Turn stored file bytes into sections, either in this process or through the parser service.

Errors keep their meaning across the boundary. A file the parser rejects (`ParseError`) is a
permanent failure and comes back unchanged. A parser that cannot be reached raises
`ParserUnavailable`, which the worker treats like any other infrastructure failure and retries. A
parser that timed out or crashed on this file is asked again: the cheap first pass twice more, a
batch of pages for text recognition once more after a timeout and twice more after a crash. Then
the file fails with `parser_failed`, or for a PDF the pages in that batch are named as unread and
the rest of the file is kept.

Recognition runs in batches of a few pages, one subprocess each, with the job lease renewed before
every request, so a long scan neither outlives its lease nor loses everything when one batch fails.
"""

import asyncio
import base64
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

import httpx

from atlas.config import Settings
from atlas.ingestion.parsers import (
    ParseError,
    ParseResult,
    Picture,
    Section,
    finish,
    parse_full,
    pictures_of,
)
from atlas.ingestion.parsers.base import OCR_BATCH, describe_pages
from atlas.ingestion.parsers.ocr import IMAGE_MIMES
from atlas.ingestion.parsers.tables import tables_of

CRASH_RETRIES = 2
_TRANSIENT = {"parser_timeout", "parser_crashed"}
Progress = Callable[[], Awaitable[None]]


class ParserUnavailable(Exception):
    """The parser service could not be reached or answered nonsense. Worth trying again later."""


def _sections(items: list[dict[str, Any]]) -> list[Section]:
    return [Section(s["text"], s.get("heading"), s.get("page"), s.get("extraction")) for s in items]


class _Clock:
    """Time spent actually reading, which is what the file budget counts. Waiting for a free
    reader is not counted: other people's files being ahead in line is not this file's fault."""

    def __init__(self) -> None:
        self.reading = 0.0


async def _call(
    http: httpx.AsyncClient,
    settings: Settings,
    path: str,
    data: bytes,
    headers: dict[str, str],
    *,
    timeout: float,  # noqa: ASYNC109
    timeout_retries: int,
    crash_retries: int,
    clock: _Clock,
    progress: Progress | None,
    key: str = "sections",
    deadline: float | None = None,
) -> dict[str, Any]:
    """One request with the retry rules. Returns the body, raises ParseError or ParserUnavailable.

    A timeout and a crash are counted apart: a file that takes too long once will usually take too
    long again, so it gets fewer repeats than a one-off crash. A "busy" answer is neither: the job
    renews its lease, waits and asks again, up to a total wait, then gives up as unavailable so the
    worker retries the job later.
    """
    timeouts = crashes = 0
    waited = 0.0
    while True:
        if progress is not None:
            await progress()
        began = time.monotonic()
        try:
            resp = await http.post(path, content=data, headers=headers, timeout=timeout)
        except httpx.TransportError as exc:
            raise ParserUnavailable(type(exc).__name__) from exc
        try:
            body = resp.json()
        except ValueError as exc:
            raise ParserUnavailable("bad_response") from exc
        if resp.status_code == 200 and isinstance(body.get(key), list):
            clock.reading += time.monotonic() - began
            return dict(body)
        error = body.get("error") or {}
        code = str(error.get("code", ""))
        if resp.status_code == 422 and code:
            raise ParseError(code, str(error.get("message", "The file could not be read.")))
        if code == "parser_busy":
            out_of_time = deadline is not None and time.monotonic() >= deadline
            if waited >= settings.parser_busy_wait_seconds or out_of_time:
                raise ParserUnavailable("busy")
            await asyncio.sleep(settings.parser_busy_poll_seconds)
            waited += settings.parser_busy_poll_seconds + (time.monotonic() - began)
            continue
        clock.reading += time.monotonic() - began
        if code not in _TRANSIENT:
            raise ParserUnavailable(f"status_{resp.status_code}")
        if code == "parser_timeout":
            timeouts += 1
        else:
            crashes += 1
        if timeouts > timeout_retries or crashes > crash_retries:
            raise ParseError(
                "parser_failed", "The file could not be read. It may be damaged or too complex."
            )


async def parse_document(
    settings: Settings,
    mime: str,
    data: bytes,
    filename: str | None,
    *,
    client: httpx.AsyncClient | None = None,
    progress: Progress | None = None,
    deadline: float | None = None,
) -> ParseResult:
    if settings.parser_mode == "inprocess":
        return parse_full(mime, data, filename)

    base = {"X-Atlas-Mime": mime, "X-Atlas-Filename": quote(filename or "", safe="")}
    own = client is None
    http = client or httpx.AsyncClient(
        base_url=settings.parser_url, timeout=settings.parser_request_seconds, trust_env=False
    )
    try:
        clock = _Clock()
        first = await _call(
            http,
            settings,
            "/parse",
            data,
            base,
            timeout=settings.parser_request_seconds,
            timeout_retries=CRASH_RETRIES,
            crash_retries=CRASH_RETRIES,
            clock=clock,
            progress=progress,
            deadline=deadline,
        )
        sections = _sections(first["sections"])
        notes = [str(n) for n in first.get("notes", [])]
        pages = [int(p) for p in first.get("ocr_pages", [])]
        for start in range(0, len(pages), OCR_BATCH):
            batch = pages[start : start + OCR_BATCH]
            late = deadline is not None and time.monotonic() >= deadline
            if clock.reading > settings.parser_ocr_file_budget_seconds or late:
                notes.append(
                    f"Pages {describe_pages(pages[start:])} are scans that were not read"
                    " (reading this file took too long)."
                )
                break
            try:
                got = await _call(
                    http,
                    settings,
                    "/ocr",
                    data,
                    {**base, "X-Atlas-Pages": ",".join(str(p) for p in batch)},
                    timeout=settings.parser_ocr_request_seconds,
                    timeout_retries=1,
                    crash_retries=CRASH_RETRIES,
                    clock=clock,
                    progress=progress,
                    deadline=deadline,
                )
            except ParseError:
                if mime in IMAGE_MIMES:
                    raise
                notes.append(f"Pages {describe_pages(batch)} could not be read.")
                continue
            sections += _sections(got["sections"])
            notes += [str(n) for n in got.get("notes", [])]
        if mime == "application/pdf":
            sections.sort(key=lambda s: s.page or 0)
        return finish(sections, notes)
    finally:
        if own:
            await http.aclose()


async def extract_pictures(
    settings: Settings,
    mime: str,
    data: bytes,
    filename: str | None,
    *,
    client: httpx.AsyncClient | None = None,
    progress: Progress | None = None,
    deadline: float | None = None,
) -> tuple[list[Picture], list[str]]:
    """The pictures of a file that a vision model may describe, and notes about any left out.

    Failures here never fail the file: the caller treats an unavailable or failing parser as "no
    pictures this time" and says so in the file's notes.
    """
    if settings.parser_mode == "inprocess":
        return pictures_of(mime, data)
    base = {"X-Atlas-Mime": mime, "X-Atlas-Filename": quote(filename or "", safe="")}
    own = client is None
    http = client or httpx.AsyncClient(
        base_url=settings.parser_url, timeout=settings.parser_request_seconds, trust_env=False
    )
    try:
        body = await _call(
            http,
            settings,
            "/pictures",
            data,
            base,
            timeout=settings.parser_ocr_request_seconds,
            timeout_retries=1,
            crash_retries=CRASH_RETRIES,
            clock=_Clock(),
            progress=progress,
            key="pictures",
            deadline=deadline,
        )
    finally:
        if own:
            await http.aclose()
    try:
        pictures = [Picture(p.get("page"), base64.b64decode(p["png"])) for p in body["pictures"]]
    except (KeyError, TypeError, ValueError) as exc:
        raise ParserUnavailable("bad_response") from exc
    return pictures, [str(n) for n in body.get("notes", [])]


async def read_tables(
    settings: Settings,
    mime: str,
    data: bytes,
    filename: str | None,
    *,
    client: httpx.AsyncClient | None = None,
    progress: Progress | None = None,
    deadline: float | None = None,
) -> list[dict[str, Any]]:
    """The rows of a spreadsheet, for the source viewer. The caller carries on without them."""
    if settings.parser_mode == "inprocess":
        return tables_of(mime, data)
    base = {"X-Atlas-Mime": mime, "X-Atlas-Filename": quote(filename or "", safe="")}
    own = client is None
    http = client or httpx.AsyncClient(
        base_url=settings.parser_url, timeout=settings.parser_request_seconds, trust_env=False
    )
    try:
        body = await _call(
            http,
            settings,
            "/tables",
            data,
            base,
            timeout=settings.parser_request_seconds,
            timeout_retries=0,
            crash_retries=0,
            clock=_Clock(),
            progress=progress,
            key="tables",
            deadline=deadline,
        )
    finally:
        if own:
            await http.aclose()
    return list(body["tables"])
