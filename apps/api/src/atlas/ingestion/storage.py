"""Object storage for original uploads (S3 API: SeaweedFS in Compose)."""

import asyncio
from typing import Any, Protocol

from atlas.config import Settings


class ObjectMissing(KeyError):
    """Nothing is stored under this key."""


def rows_key(storage_key: str) -> str:
    """Where a spreadsheet's rows are kept, beside its original."""
    return f"{storage_key.rsplit('/', 1)[0]}/tables.json"


class ObjectStore(Protocol):
    @property
    def sealing(self) -> bool:
        """Whether what is put now is encrypted."""
        ...

    async def check(self) -> None:
        """Raise if the encryption key does not fit what is stored."""
        ...

    async def put(self, key: str, data: bytes, content_type: str) -> None: ...

    # sealed: the database recorded the file as encrypted. Only the sealing wrapper can tell.
    async def get(self, key: str, sealed: bool = False) -> bytes: ...
    async def delete(self, key: str) -> None: ...
    async def list(self, prefix: str) -> list[str]: ...


class MemoryStore:
    """In-process store for tests."""

    sealing = False

    async def check(self) -> None:
        return None

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = data

    async def get(self, key: str, sealed: bool = False) -> bytes:
        if key not in self.objects:
            raise ObjectMissing(key)
        return self.objects[key]

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    async def list(self, prefix: str) -> list[str]:
        return sorted(k for k in self.objects if k.startswith(prefix))


class S3Store:
    sealing = False

    async def check(self) -> None:
        return None

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client: Any = None
        self._bucket_ready = False

    def _c(self) -> Any:
        if self._client is None:
            import boto3
            from botocore.config import Config

            self._client = boto3.client(
                "s3",
                endpoint_url=self._settings.storage_endpoint,
                aws_access_key_id=self._settings.storage_access_key,
                aws_secret_access_key=self._settings.storage_secret_key,
                region_name="us-east-1",
                config=Config(
                    s3={"addressing_style": "path"},
                    retries={"max_attempts": 3},
                    connect_timeout=3,
                    read_timeout=20,
                ),
            )
        return self._client

    def _ensure_bucket(self) -> None:
        if self._bucket_ready:
            return
        c = self._c()
        try:
            c.head_bucket(Bucket=self._settings.storage_bucket)
        except Exception:  # noqa: BLE001 - any failure means "try to create it"
            c.create_bucket(Bucket=self._settings.storage_bucket)
        self._bucket_ready = True

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        def run() -> None:
            self._ensure_bucket()
            self._c().put_object(
                Bucket=self._settings.storage_bucket, Key=key, Body=data, ContentType=content_type
            )

        await asyncio.to_thread(run)

    async def get(self, key: str, sealed: bool = False) -> bytes:
        def run() -> bytes:
            # On a fresh install a read can come before the first write (the key check does).
            self._ensure_bucket()
            client = self._c()
            try:
                obj = client.get_object(Bucket=self._settings.storage_bucket, Key=key)
            except client.exceptions.NoSuchKey as exc:
                raise ObjectMissing(key) from exc
            return bytes(obj["Body"].read())

        return await asyncio.to_thread(run)

    async def list(self, prefix: str) -> list[str]:
        def run() -> list[str]:
            self._ensure_bucket()
            pages = self._c().get_paginator("list_objects_v2")
            return [
                item["Key"]
                for page in pages.paginate(Bucket=self._settings.storage_bucket, Prefix=prefix)
                for item in page.get("Contents", [])
            ]

        return await asyncio.to_thread(run)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(
            lambda: self._c().delete_object(Bucket=self._settings.storage_bucket, Key=key)
        )
