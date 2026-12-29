"""The scanner client against a stand-in that speaks clamd's INSTREAM protocol."""

import asyncio

import pytest

from atlas import scanning


async def stand_in(reply: bytes, seen: list[bytes]) -> asyncio.Server:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        assert await reader.readuntil(b"\0") == b"zINSTREAM\0"
        got = b""
        while size := int.from_bytes(await reader.readexactly(4), "big"):
            got += await reader.readexactly(size)
        seen.append(got)
        writer.write(reply)
        await writer.drain()
        writer.close()

    return await asyncio.start_server(handle, "127.0.0.1", 0)


async def ask(reply: bytes, data: bytes = b"hello") -> list[bytes]:
    seen: list[bytes] = []
    server = await stand_in(reply, seen)
    async with server:
        port = server.sockets[0].getsockname()[1]
        await scanning.scan(f"127.0.0.1:{port}", data, seconds=5)
    return seen


async def test_a_clean_file_arrives_whole() -> None:
    data = bytes(range(256)) * 1000  # several blocks
    assert await ask(b"stream: OK\0", data) == [data]


async def test_an_infected_file_is_named() -> None:
    with pytest.raises(scanning.Infected) as caught:
        await ask(b"stream: Eicar-Test-Signature FOUND\0")
    assert caught.value.signature == "Eicar-Test-Signature"


async def test_a_file_over_the_scanner_limit_is_not_called_clean() -> None:
    with pytest.raises(scanning.TooLargeToScan):
        await ask(b"INSTREAM size limit exceeded. ERROR\0")


@pytest.mark.parametrize("reply", [b"", b"stream: something ERROR\0", b"OK\0"])
async def test_anything_else_is_no_verdict(reply: bytes) -> None:
    with pytest.raises(scanning.ScannerUnavailable):
        await ask(reply)


@pytest.mark.parametrize("address", ["127.0.0.1:1", "nonsense", "127.0.0.1:x"])
async def test_an_unreachable_scanner_is_no_verdict(address: str) -> None:
    with pytest.raises(scanning.ScannerUnavailable):
        await scanning.scan(address, b"x", seconds=5)
