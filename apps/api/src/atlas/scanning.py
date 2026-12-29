"""Ask ClamAV whether a file is clean, over clamd's own INSTREAM protocol."""

import asyncio

_BLOCK = 64 * 1024


class ScannerUnavailable(Exception):
    """No verdict. The file must wait: it is neither clean nor infected."""


class Infected(Exception):
    def __init__(self, signature: str) -> None:
        super().__init__(signature)
        self.signature = signature


class TooLargeToScan(Exception):
    """The file is over the scanner's own size limit."""


async def scan(address: str, data: bytes, seconds: float = 120.0) -> None:
    """Returns if the file is clean. address is host:port."""
    host, _, port = address.rpartition(":")
    try:
        async with asyncio.timeout(seconds):
            reply = await _instream(host, int(port), data)
    except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError) as exc:
        raise ScannerUnavailable(type(exc).__name__) from exc
    if reply == "stream: OK":
        return
    if reply.startswith("stream: ") and reply.endswith(" FOUND"):
        raise Infected(reply.removeprefix("stream: ").removesuffix(" FOUND")[:100])
    if "size limit exceeded" in reply:
        raise TooLargeToScan
    raise ScannerUnavailable(reply[:100] or "no reply")


async def _instream(host: str, port: int, data: bytes) -> str:
    reader, writer = await asyncio.open_connection(host, port)
    try:
        try:
            writer.write(b"zINSTREAM\0")
            for i in range(0, len(data), _BLOCK):
                block = data[i : i + _BLOCK]
                writer.write(len(block).to_bytes(4, "big") + block)
                await writer.drain()
            writer.write((0).to_bytes(4, "big"))
            await writer.drain()
        except ConnectionError:
            pass  # clamd hangs up early on a file over its limit, after saying why
        reply = await reader.read(1024)
        return reply.split(b"\0")[0].decode("utf-8", "replace").strip()
    finally:
        writer.close()
