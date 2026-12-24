"""Fetch a web page or file for ingestion without letting it reach anything internal.

Fetching a URL for a user is a way to make the server send requests, so every step here assumes
the address is hostile:

- only http and https, only ports 80 and 443, no credentials in the address
- the name is resolved by us, and every address it resolves to must be globally routable; the
  check runs inside the connection itself, so the address that was checked is the address that is
  used (a second DNS answer cannot redirect it afterwards)
- redirects are followed by hand and each hop is checked again
- one overall deadline, a hard size cap on the bytes actually received, no compression, no
  cookies, no proxy settings from the environment
"""

import asyncio
import ipaddress
import socket
import ssl
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import httpcore

from atlas.config import Settings
from atlas.ingestion.parsers import SUPPORTED_EXTENSIONS, safe_filename
from atlas.ingestion.parsers.office import DOCX_MIME, PPTX_MIME, XLSX_MIME

Resolver = Callable[[str, int], Awaitable[list[str]]]

MAX_URL_LENGTH = 2048
_URL_SAFE = "%/:@!$&'()*+,;=-._~"
_REDIRECTS = {301, 302, 303, 307, 308}
_TIMEOUTS = {"connect": 5.0, "read": 8.0, "write": 5.0, "pool": 2.0}
_HEADERS = [
    (b"User-Agent", b"AtlasKnowledge-Fetcher/1"),
    (
        b"Accept",
        b"text/html,application/pdf,text/plain,text/markdown,text/csv,application/json,*/*;q=0.1",
    ),
    (b"Accept-Encoding", b"identity"),
]
_BY_TYPE = {
    "text/html": ".html",
    "application/xhtml+xml": ".html",
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/csv": ".csv",
    "application/json": ".json",
    DOCX_MIME: ".docx",
    XLSX_MIME: ".xlsx",
    PPTX_MIME: ".pptx",
    "message/rfc822": ".eml",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/tiff": ".tif",
}
_GENERIC = {"", "application/octet-stream", "binary/octet-stream"}
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class FetchError(Exception):
    """A problem with the address or the page. `status` is the HTTP status to answer with."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Fetched:
    data: bytes
    url: str  # the address after redirects, without a fragment
    filename: str  # a safe name with an extension that matches the content
    requested: str = ""  # the address that was asked for, normalised, before any redirect


async def system_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(i[4][0]) for i in infos))


def is_public(address: str) -> bool:
    """True only for an address that is globally routable, however it is written."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            candidates.append(ip.ipv4_mapped)
        if ip.sixtofour:
            candidates.append(ip.sixtofour)
        if ip.teredo:
            candidates.extend(ip.teredo)
        if ip in _NAT64:
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return all(c.is_global and not c.is_multicast for c in candidates)


class GuardedBackend(httpcore.AsyncNetworkBackend):
    """Resolves the name, refuses non-public addresses, and connects to the checked address."""

    def __init__(
        self, resolver: Resolver, inner: httpcore.AsyncNetworkBackend, *, allow_private: bool
    ) -> None:
        self._resolver = resolver
        self._inner = inner
        self._allow_private = allow_private

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            addresses = await self._resolver(host, port)
        except OSError as exc:
            raise FetchError("fetch_failed", "The address could not be found.", 502) from exc
        if not addresses:
            raise FetchError("fetch_failed", "The address could not be found.", 502)
        if not self._allow_private and not all(is_public(a) for a in addresses):
            raise FetchError("url_blocked", "That address points to a private or internal network.")
        last: Exception | None = None
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except httpcore.ConnectError as exc:
                last = exc
        raise FetchError("fetch_failed", "The site could not be reached.", 502) from last

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise FetchError("url_blocked", "That address is not allowed.")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class Fetcher:
    def __init__(
        self,
        settings: Settings,
        *,
        resolver: Resolver = system_resolver,
        inner: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._s = settings
        self._backend = GuardedBackend(
            resolver,
            inner or httpcore.AnyIOBackend(),
            allow_private=settings.url_allow_private_addresses_for_dev_only,
        )
        self._allowed = [
            h.strip().lower() for h in settings.url_allowed_hosts.split(",") if h.strip()
        ]

    def check_url(self, url: str) -> str:
        """Validate an address (also used for every redirect) and return it normalised."""
        url = url.strip()
        if not url or len(url) > MAX_URL_LENGTH or any(ord(c) < 33 for c in url):
            raise FetchError(
                "url_invalid", "Enter a full web address that starts with http or https."
            )
        try:
            parts = urlsplit(url)
            port = parts.port
            host = (parts.hostname or "").lower()
        except ValueError as exc:
            raise FetchError("url_invalid", "That web address could not be read.") from exc
        if parts.scheme not in ("http", "https") or not host:
            raise FetchError(
                "url_invalid", "Enter a full web address that starts with http or https."
            )
        if parts.username is not None or parts.password is not None:
            raise FetchError(
                "url_invalid", "Web addresses with a user name or password are not allowed."
            )
        if port not in (None, 80, 443):
            raise FetchError("url_blocked", "Only the standard web ports (80 and 443) are allowed.")
        try:
            if ":" not in host:  # an IPv6 literal is not a name
                host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise FetchError("url_invalid", "That web address could not be read.") from exc
        if self._allowed and not any(host == h or host.endswith("." + h) for h in self._allowed):
            raise FetchError(
                "url_blocked", "That site is not on this server's list of allowed sites."
            )
        shown = f"[{host}]" if ":" in host else host
        netloc = shown if port is None else f"{shown}:{port}"
        # Letters outside ASCII become percent escapes. Existing escapes stay as they are.
        path = quote(parts.path or "/", safe=_URL_SAFE)
        query = quote(parts.query, safe=_URL_SAFE + "?")
        return urlunsplit((parts.scheme, netloc, path, query, ""))

    async def fetch(self, url: str) -> Fetched:
        first = self.check_url(url)
        try:
            async with asyncio.timeout(self._s.url_fetch_deadline_seconds):
                got = await self._fetch(first)
                return Fetched(got.data, got.url, got.filename, first)
        except TimeoutError as exc:
            raise FetchError("fetch_timeout", "The site took too long to answer.", 504) from exc

    async def _fetch(self, current: str) -> Fetched:
        limit = self._s.max_upload_bytes
        async with httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(),
            network_backend=self._backend,
            max_connections=1,
            retries=0,
        ) as pool:
            for hop in range(self._s.url_max_redirects + 1):
                try:
                    async with pool.stream(
                        "GET", current, headers=_HEADERS, extensions={"timeout": _TIMEOUTS}
                    ) as response:
                        if response.status in _REDIRECTS:
                            target = _header(response, b"location")
                            if not target or hop == self._s.url_max_redirects:
                                raise FetchError(
                                    "too_many_redirects", "The address redirects too many times."
                                )
                            current = self.check_url(urljoin(current, target))
                            continue
                        if not 200 <= response.status < 300:
                            raise FetchError(
                                "fetch_failed",
                                f"The site answered with status {response.status}.",
                                502,
                            )
                        return await _read(response, current, limit)
                except httpcore.TimeoutException as exc:
                    raise FetchError(
                        "fetch_timeout", "The site took too long to answer.", 504
                    ) from exc
                except (
                    httpcore.ConnectError,
                    httpcore.NetworkError,
                    httpcore.ProtocolError,
                ) as exc:
                    raise FetchError("fetch_failed", "The site could not be reached.", 502) from exc
        raise FetchError("too_many_redirects", "The address redirects too many times.")


def _header(response: httpcore.Response, name: bytes) -> str:
    for k, v in response.headers:
        if k.lower() == name:
            try:
                return v.decode("utf-8").strip()  # some servers send raw UTF-8 in Location
            except UnicodeDecodeError:
                return v.decode("latin-1").strip()
    return ""


async def _read(response: httpcore.Response, url: str, limit: int) -> Fetched:
    if _header(response, b"content-encoding").lower() not in ("", "identity"):
        raise FetchError(
            "unsupported_encoding", "The site sent compressed data that cannot be read."
        )
    length = _header(response, b"content-length")
    if length.isdigit() and int(length) > limit:
        raise FetchError(
            "file_too_large", f"Files are limited to {limit // (1024 * 1024)} MB.", 413
        )
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_stream():
        total += len(chunk)
        if total > limit:
            raise FetchError(
                "file_too_large", f"Files are limited to {limit // (1024 * 1024)} MB.", 413
            )
        chunks.append(chunk)
    ctype = _header(response, b"content-type").split(";")[0].strip().lower()
    return Fetched(b"".join(chunks), url, filename_for(url, ctype))


def filename_for(url: str, content_type: str) -> str:
    """A safe file name whose extension matches the content, so type detection can run on it."""
    parts = urlsplit(url)
    path = PurePath(parts.path)
    path_ext = path.suffix.lower()
    from_type = _BY_TYPE.get(content_type)
    ext: str | None
    if content_type in _GENERIC or (
        content_type == "text/plain" and path_ext in SUPPORTED_EXTENSIONS and path_ext != ".txt"
    ):
        ext = path_ext if path_ext in SUPPORTED_EXTENSIONS else None
    else:
        ext = from_type
    if ext is None:
        raise FetchError("unsupported_content_type", "That kind of file is not supported.")
    stem = path.stem if path.suffix else path.name
    return safe_filename(f"{stem or parts.hostname or 'page'}{ext}")
