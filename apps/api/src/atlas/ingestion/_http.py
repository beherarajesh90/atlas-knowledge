"""One HTTP connection pool per live event loop, shared by every call of an index backend."""

import asyncio

import httpx


class _Shared:
    """Lets `async with pool.client() as c` borrow a shared client without closing it."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def __aenter__(self) -> httpx.AsyncClient:
        return self._client

    async def __aexit__(self, *exc: object) -> None:
        return None


class LoopClients:
    """Building a client for each call costs several milliseconds of CPU (it loads the TLS
    certificates even for a plain http address), which capped search at about 25 requests a
    second on one core. A client belongs to the loop that made it. The API has one loop for its
    whole life, but the worker starts a new loop for every job, so clients whose loop has closed
    are dropped here, and their sockets close with them.
    """

    def __init__(
        self,
        url: str,
        *,
        timeout: float = 30,
        max_connections: int = 64,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._headers = headers or {}
        self._url = url.rstrip("/")
        self._timeout = timeout
        self._max = max_connections
        self._clients: dict[asyncio.AbstractEventLoop, httpx.AsyncClient] = {}

    def client(self) -> _Shared:
        for old in [loop for loop in self._clients if loop.is_closed()]:
            del self._clients[old]
        loop = asyncio.get_running_loop()
        client = self._clients.get(loop)
        if client is None:
            client = httpx.AsyncClient(
                base_url=self._url,
                timeout=self._timeout,
                headers=self._headers,
                limits=httpx.Limits(max_connections=self._max),
            )
            self._clients[loop] = client
        return _Shared(client)
