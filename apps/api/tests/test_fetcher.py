"""Fetching web addresses: the destinations that must be refused, and the limits that must hold.

Network access is replaced by a scripted backend that serves canned HTTP responses by address.
`connected` records every address the fetcher actually connected to, so a test can show that a
blocked address was never contacted at all, not just that the result was thrown away.
"""

import asyncio
import ipaddress
from collections.abc import Iterable
from typing import Any

import httpcore
import pytest

from atlas.config import Settings, get_settings
from atlas.ingestion.fetcher import (
    Fetcher,
    FetchError,
    filename_for,
    is_public,
    system_resolver,
)

PUBLIC = "93.184.216.34"
PUBLIC2 = "93.184.216.35"


def page(body: bytes, ctype: str = "text/html", extra: str = "", status: str = "200 OK") -> bytes:
    head = (
        f"HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
        f"Connection: close\r\n{extra}\r\n"
    )
    return head.encode() + body


def redirect(location: str) -> bytes:
    return (
        f"HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\n"
        f"Connection: close\r\n\r\n"
    ).encode()


class Scripted(httpcore.AsyncNetworkBackend):
    def __init__(self, pages: dict[str, bytes]) -> None:
        self.pages = pages
        self.connected: list[str] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        self.connected.append(host)
        return httpcore.AsyncMockStream([self.pages[host]])

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise AssertionError("no unix sockets")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


NAMES: dict[str, list[str]] = {
    "good.test": [PUBLIC],
    "good2.test": [PUBLIC2],
    "internal.test": ["10.0.0.5"],
    "metadata.test": ["169.254.169.254"],
    "loopback.test": ["127.0.0.1"],
    "mixed.test": [PUBLIC, "10.0.0.5"],
    "v6loop.test": ["::1"],
    "mapped.test": ["::ffff:127.0.0.1"],
    "nat64.test": ["64:ff9b::a00:1"],
}


async def resolver(host: str, port: int) -> list[str]:
    if host in NAMES:
        return NAMES[host]
    try:
        ipaddress.ip_address(host)  # the system resolver returns a literal address as it is
    except ValueError:
        raise OSError("no such name") from None
    return [host]


def settings(**kw: object) -> Settings:
    return get_settings().model_copy(
        update={"url_allow_private_addresses_for_dev_only": False, **kw}
    )


def make(pages: dict[str, bytes], **kw: object) -> tuple[Fetcher, Scripted]:
    backend = Scripted(pages)
    return Fetcher(settings(**kw), resolver=resolver, inner=backend), backend


async def code_of(f: Fetcher, url: str) -> str:
    with pytest.raises(FetchError) as exc:
        await f.fetch(url)
    return exc.value.code


# ---------- which addresses count as public ----------


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1",
        "0.0.0.0", "224.0.0.1", "255.255.255.255", "192.0.2.1", "::1", "::", "fe80::1", "fc00::1",
        "ff02::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "2002:7f00:1::", "64:ff9b::a00:1",
        "not an address", "",
    ],
)  # fmt: skip
def test_non_public_addresses_are_refused(address: str) -> None:
    assert not is_public(address)


@pytest.mark.parametrize("address", [PUBLIC, "8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"])
def test_public_addresses_are_allowed(address: str) -> None:
    assert is_public(address)


@pytest.mark.parametrize("host", ["2130706433", "0x7f.0.0.1", "127.1", "0177.0.0.1", "localhost"])
async def test_odd_spellings_of_loopback_never_resolve_to_a_public_address(host: str) -> None:
    try:
        addresses = await system_resolver(host, 80)
    except OSError:
        return  # this platform does not accept that spelling at all
    assert addresses and not any(is_public(a) for a in addresses)


# ---------- the address itself ----------


@pytest.mark.parametrize(
    "url",
    [
        "", "   ", "ftp://good.test/x", "file:///etc/passwd", "gopher://good.test/",
        "javascript:alert(1)", "http://", "good.test/page", "http://good.test:8080/",
        "http://good.test:22/", "http://good.test:6379/", "http://user:pw@good.test/",
        "http://good.test/a b", "http://good.test/" + "a" * 2100,
    ],
)  # fmt: skip
def test_bad_addresses_are_refused(url: str) -> None:
    f, _ = make({})
    with pytest.raises(FetchError) as exc:
        f.check_url(url)
    assert exc.value.code in {"url_invalid", "url_blocked"}


def test_addresses_are_normalised() -> None:
    f, _ = make({})
    assert f.check_url("HTTPS://Good.Test/a?b=1#frag") == "https://good.test/a?b=1"
    assert f.check_url("http://good.test") == "http://good.test/"
    assert f.check_url("http://good.test:80/x") == "http://good.test:80/x"


def test_allowed_hosts_list_covers_subdomains_only() -> None:
    f, _ = make({}, url_allowed_hosts="docs.example.com, wiki.test")
    assert f.check_url("https://docs.example.com/a")
    assert f.check_url("https://eu.wiki.test/a")
    for bad in (
        "https://example.com/",
        "https://evildocs.example.com.attacker.test/",
        "http://good.test/",
    ):
        with pytest.raises(FetchError) as exc:
            f.check_url(bad)
        assert exc.value.code == "url_blocked"


# ---------- connecting ----------


async def test_a_public_page_is_fetched_and_named() -> None:
    f, backend = make({PUBLIC: page(b"<html><title>T</title><body><p>Hello</p></body></html>")})
    got = await f.fetch("http://good.test/handbook/leave")
    assert got.filename == "leave.html" and got.url == "http://good.test/handbook/leave"
    assert b"Hello" in got.data and backend.connected == [PUBLIC]


@pytest.mark.parametrize(
    "host",
    [
        "internal.test", "metadata.test", "loopback.test", "mixed.test",
        "v6loop.test", "mapped.test", "nat64.test",
    ],
)  # fmt: skip
async def test_internal_destinations_are_never_contacted(host: str) -> None:
    f, backend = make({a: page(b"secret") for addrs in NAMES.values() for a in addrs})
    assert await code_of(f, f"http://{host}/admin") == "url_blocked"
    assert backend.connected == []


async def test_a_name_that_does_not_exist_is_a_clean_failure() -> None:
    f, backend = make({})
    assert await code_of(f, "http://nowhere.test/") == "fetch_failed"
    assert backend.connected == []


async def test_a_redirect_to_an_internal_address_is_blocked_on_the_hop() -> None:
    f, backend = make({PUBLIC: redirect("http://internal.test/admin"), "10.0.0.5": page(b"secret")})
    assert await code_of(f, "http://good.test/start") == "url_blocked"
    assert backend.connected == [PUBLIC]


async def test_redirects_are_followed_within_the_limit_and_checked_each_time() -> None:
    f, backend = make(
        {PUBLIC: redirect("http://good2.test/next"), PUBLIC2: page(b"<p>arrived</p>")}
    )
    got = await f.fetch("http://good.test/start")
    assert got.url == "http://good2.test/next" and backend.connected == [PUBLIC, PUBLIC2]


@pytest.mark.parametrize(
    ("location", "code"),
    [
        ("http://good.test:8080/x", "url_blocked"),
        ("ftp://good.test/x", "url_invalid"),
        ("file:///etc/passwd", "url_invalid"),
        ("http://user:pw@good.test/", "url_invalid"),
    ],
)
async def test_redirects_to_forbidden_forms_are_refused(location: str, code: str) -> None:
    f, _ = make({PUBLIC: redirect(location)})
    assert await code_of(f, "http://good.test/") == code


async def test_redirect_loops_stop() -> None:
    f, _ = make({PUBLIC: redirect("http://good2.test/"), PUBLIC2: redirect("http://good.test/")})
    assert await code_of(f, "http://good.test/") == "too_many_redirects"


async def test_the_checked_address_is_the_one_connected_to() -> None:
    """The name is resolved once, inside the connection. A second, different DNS answer cannot
    send the request somewhere else, because there is no second lookup."""
    answers = iter([[PUBLIC], ["10.0.0.5"], ["10.0.0.5"]])

    async def flipping(host: str, port: int) -> list[str]:
        return next(answers)

    backend = Scripted({PUBLIC: page(b"<p>ok</p>"), "10.0.0.5": page(b"secret")})
    f = Fetcher(settings(), resolver=flipping, inner=backend)
    await f.fetch("http://good.test/")
    assert backend.connected == [PUBLIC]


async def test_private_addresses_work_only_with_the_development_switch() -> None:
    backend = Scripted({"127.0.0.1": page(b"<p>local</p>")})
    allowed = Fetcher(
        settings(url_allow_private_addresses_for_dev_only=True), resolver=resolver, inner=backend
    )
    assert (await allowed.fetch("http://loopback.test/")).data.endswith(b"local</p>")
    refused, _ = make({"127.0.0.1": page(b"x")})
    assert await code_of(refused, "http://loopback.test/") == "url_blocked"
    assert get_settings().url_allow_private_addresses_for_dev_only is False


# ---------- what comes back ----------


async def test_status_errors_and_compression_are_refused() -> None:
    f, _ = make({PUBLIC: page(b"nope", status="404 Not Found")})
    assert await code_of(f, "http://good.test/") == "fetch_failed"
    g, _ = make({PUBLIC: page(b"\x1f\x8b", extra="Content-Encoding: gzip\r\n")})
    assert await code_of(g, "http://good.test/") == "unsupported_encoding"


async def test_declared_and_actual_size_are_both_capped() -> None:
    f, _ = make({PUBLIC: page(b"x" * 500)}, max_upload_bytes=100)
    assert await code_of(f, "http://good.test/") == "file_too_large"
    # No Content-Length: the cap applies to the bytes actually received.
    body = b"y" * 500
    raw = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\n" + body
    g, _ = make({PUBLIC: raw}, max_upload_bytes=100)
    assert await code_of(g, "http://good.test/") == "file_too_large"


class Slow(httpcore.AsyncNetworkStream):
    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:  # noqa: ASYNC109
        await asyncio.sleep(30)
        return b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:  # noqa: ASYNC109
        return None

    async def aclose(self) -> None:
        return None


async def test_a_slow_site_hits_the_overall_deadline() -> None:
    class SlowBackend(Scripted):
        async def connect_tcp(self, *a: Any, **k: Any) -> httpcore.AsyncNetworkStream:
            return Slow()

    f = Fetcher(settings(url_fetch_deadline_seconds=0.3), resolver=resolver, inner=SlowBackend({}))
    assert await code_of(f, "http://good.test/") == "fetch_timeout"


@pytest.mark.parametrize(
    ("url", "ctype", "expected"),
    [
        ("http://a.test/leave", "text/html", "leave.html"),
        ("http://a.test/", "text/html", "a.test.html"),
        ("http://a.test/files/report.pdf", "application/pdf", "report.pdf"),
        ("http://a.test/files/report.pdf", "application/octet-stream", "report.pdf"),
        ("http://a.test/README.md", "text/plain", "README.md"),
        ("http://a.test/data.csv", "text/csv", "data.csv"),
        ("http://a.test/photos/board", "image/png", "board.png"),
        ("http://a.test/photos/scan.jpeg", "application/octet-stream", "scan.jpeg"),
        ("http://a.test/notes.txt", "text/plain", "notes.txt"),
        ("http://a.test/../../etc/passwd", "text/plain", "passwd.txt"),
    ],
)
def test_file_names_match_the_content(url: str, ctype: str, expected: str) -> None:
    assert filename_for(url, ctype) == expected


@pytest.mark.parametrize(
    ("url", "ctype"),
    [
        ("http://a.test/x.gif", "image/gif"),
        ("http://a.test/x", "application/octet-stream"),
        ("http://a.test/x.exe", "application/octet-stream"),
        ("http://a.test/x.zip", "application/zip"),
        ("http://a.test/x", "video/mp4"),
    ],
)
def test_unsupported_content_is_refused(url: str, ctype: str) -> None:
    with pytest.raises(FetchError) as exc:
        filename_for(url, ctype)
    assert exc.value.code == "unsupported_content_type"


# ---------- addresses that used to crash the HTTP layer ----------


async def test_non_ascii_paths_are_percent_encoded_and_fetched() -> None:
    f, backend = make({PUBLIC: page(b"<p>Zurich</p>")})
    got = await f.fetch("http://good.test/wiki/Z\u00fcrich?q=caf\u00e9&x=%20ok")
    assert got.url == "http://good.test/wiki/Z%C3%BCrich?q=caf%C3%A9&x=%20ok"  # no double encoding
    assert backend.connected == [PUBLIC]


async def test_a_redirect_with_raw_utf8_in_location_is_followed() -> None:
    raw = (
        b"HTTP/1.1 302 Found\r\nLocation: http://good2.test/caf\xc3\xa9\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    f, _ = make({PUBLIC: raw, PUBLIC2: page(b"<p>ok</p>")})
    got = await f.fetch("http://good.test/start")
    assert got.url == "http://good2.test/caf%C3%A9"


@pytest.mark.parametrize(
    "url",
    ["http://[::1]/", "http://[::1]:80/x", "http://[::ffff:127.0.0.1]/", "http://[fe80::1]/",
     "http://[64:ff9b::a00:1]/"],
)  # fmt: skip
async def test_ipv6_literals_to_internal_places_are_blocked_not_crashed(url: str) -> None:
    f, backend = make({"::1": page(b"secret"), "127.0.0.1": page(b"secret")})
    assert await code_of(f, url) == "url_blocked"
    assert backend.connected == []


async def test_a_redirect_to_an_ipv6_literal_is_blocked() -> None:
    f, backend = make({PUBLIC: redirect("http://[::1]/admin")})
    assert await code_of(f, "http://good.test/") == "url_blocked"
    assert backend.connected == [PUBLIC]


async def test_a_public_ipv6_literal_is_accepted_and_normalised() -> None:
    f, _ = make({})
    assert f.check_url("http://[2606:4700:4700::1111]/x") == "http://[2606:4700:4700::1111]/x"


async def test_the_requested_address_is_kept_apart_from_where_redirects_ended() -> None:
    f, _ = make(
        {PUBLIC: redirect("http://good2.test/signed?token=abc"), PUBLIC2: page(b"<p>x</p>")}
    )
    got = await f.fetch("http://good.test/latest")
    assert got.requested == "http://good.test/latest"
    assert got.url == "http://good2.test/signed?token=abc"
