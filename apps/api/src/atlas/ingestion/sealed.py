"""Encryption of stored files.

Layout of a sealed object: MAGIC, 8 bytes naming the key, 12 bytes of nonce, then the AES-256-GCM
ciphertext and tag. The object's own key is authenticated with it, so one sealed file cannot be
put in another's place.
"""

import base64
import binascii
import hashlib
import os

import structlog
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from atlas.ingestion.storage import ObjectMissing, ObjectStore

log = structlog.get_logger()

MAGIC = b"ATLSENC1"
CHECK_KEY = "_atlas/key-check"
_CHECK_VALUE = b"atlas storage key check"


class StorageKeyError(RuntimeError):
    """The configured key does not fit what is stored. Carries no key material."""


class Unsealed(RuntimeError):
    """A file recorded as encrypted is not."""


def _decode(value: str) -> bytes:
    try:
        key = base64.b64decode(value.strip(), validate=True)
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != 32:
        raise StorageKeyError("A storage encryption key must be 32 bytes in base64.")
    return key


def _key_id(key: bytes) -> bytes:
    return hashlib.sha256(b"atlas-key-id" + key).digest()[:8]


async def check_at_startup(store: ObjectStore) -> None:
    """Refuse to start with the wrong key. Storage that can't be reached yet is left for the
    first read or write, which checks again before doing anything."""
    try:
        await store.check()
    except StorageKeyError:
        raise
    except Exception:  # noqa: BLE001 - the store raises many types
        log.warning("storage_key_not_checked", exc_info=True)


class SealedStore:
    """An object store that encrypts what it writes. Without a key it writes files as they are,
    and only checks that none was expected."""

    def __init__(self, inner: ObjectStore, key: str = "", old_keys: str = "") -> None:
        self.inner = inner
        current = _decode(key) if key else None
        others = [_decode(k) for k in old_keys.split(",") if k.strip()]
        self._current = None if current is None else _key_id(current)
        self._keys = {_key_id(k): AESGCM(k) for k in [*others, *([current] if current else [])]}
        self._checked = False

    @property
    def sealing(self) -> bool:
        return self._current is not None

    def _seal(self, key: str, data: bytes) -> bytes:
        assert self._current is not None
        nonce = os.urandom(12)
        body = self._keys[self._current].encrypt(nonce, data, key.encode())
        return MAGIC + self._current + nonce + body

    def _open(self, key: str, blob: bytes) -> bytes:
        cipher = self._keys.get(blob[8:16])
        if cipher is None:
            raise StorageKeyError("A stored file was encrypted with a key that is not configured.")
        try:
            return cipher.decrypt(blob[16:28], blob[28:], key.encode())
        except InvalidTag:
            raise StorageKeyError("A stored file does not match its encryption key.") from None

    async def check(self) -> None:
        """Stop before writing anything if the key is wrong, or missing where one was used."""
        if self._checked:
            return
        try:
            blob = await self.inner.get(CHECK_KEY)
        except ObjectMissing:
            blob = None
        if blob is not None:
            # Old keys alone are not enough: files would be written in the clear without a word.
            if self._current is None:
                raise StorageKeyError(
                    "Stored files are encrypted and ATLAS_STORAGE_ENCRYPTION_KEY is not set."
                )
            if self._open(CHECK_KEY, blob) != _CHECK_VALUE:
                raise StorageKeyError("The storage key check value is not the expected one.")
        if self._current is not None and (blob is None or blob[8:16] != self._current):
            sealed = self._seal(CHECK_KEY, _CHECK_VALUE)
            await self.inner.put(CHECK_KEY, sealed, "application/octet-stream")
        self._checked = True

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await self.check()
        if self.sealing:
            data, content_type = self._seal(key, data), "application/octet-stream"
        await self.inner.put(key, data, content_type)

    async def get(self, key: str, sealed: bool = False) -> bytes:
        """sealed says the database recorded this file as encrypted, so anything else is refused."""
        await self.check()
        blob = await self.inner.get(key)
        if self._keys and blob.startswith(MAGIC):
            return self._open(key, blob)
        if sealed:
            raise Unsealed(key)
        return blob

    async def delete(self, key: str) -> None:
        await self.inner.delete(key)

    async def list(self, prefix: str) -> list[str]:
        return await self.inner.list(prefix)
