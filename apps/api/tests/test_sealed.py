import base64

import pytest

from atlas.ingestion import sealed
from atlas.ingestion.storage import MemoryStore

OLD = base64.b64encode(b"o" * 32).decode()
NEW = base64.b64encode(b"n" * 32).decode()


def store(inner: MemoryStore, key: str = NEW, old: str = "") -> sealed.SealedStore:
    return sealed.SealedStore(inner, key, old)


async def test_what_is_stored_is_not_the_file() -> None:
    inner = MemoryStore()
    s = store(inner)
    await s.put("t/d/v/original", b"the salary table", "text/plain")
    assert b"salary" not in inner.objects["t/d/v/original"]
    assert await s.get("t/d/v/original", sealed=True) == b"the salary table"


async def test_a_file_moved_to_another_name_is_refused() -> None:
    inner = MemoryStore()
    s = store(inner)
    await s.put("t/a/original", b"one", "text/plain")
    await s.put("t/b/original", b"two", "text/plain")
    inner.objects["t/b/original"] = inner.objects["t/a/original"]
    with pytest.raises(sealed.StorageKeyError):
        await s.get("t/b/original", sealed=True)


async def test_a_plain_file_is_refused_where_an_encrypted_one_was_recorded() -> None:
    inner = MemoryStore()
    s = store(inner)
    inner.objects["t/a/original"] = b"swapped in"
    with pytest.raises(sealed.Unsealed):
        await s.get("t/a/original", sealed=True)
    assert await s.get("t/a/original") == b"swapped in"  # stored before encryption was on


async def test_a_wrong_key_stops_before_anything_is_written() -> None:
    inner = MemoryStore()
    await store(inner).put("t/a/original", b"one", "text/plain")
    wrong = store(inner, OLD)
    with pytest.raises(sealed.StorageKeyError):
        await wrong.put("t/b/original", b"two", "text/plain")
    assert "t/b/original" not in inner.objects


async def test_a_missing_key_is_noticed_where_one_was_used() -> None:
    inner = MemoryStore()
    await store(inner).put("t/a/original", b"one", "text/plain")
    with pytest.raises(sealed.StorageKeyError):
        await store(inner, "").check()


async def test_an_older_key_still_reads_and_the_check_moves_to_the_new_one() -> None:
    inner = MemoryStore()
    await store(inner, OLD).put("t/a/original", b"one", "text/plain")
    rotated = store(inner, NEW, OLD)
    assert await rotated.get("t/a/original", sealed=True) == b"one"
    await store(inner, NEW).check()  # the check value no longer needs the old key
    with pytest.raises(sealed.StorageKeyError):
        await store(inner, NEW).get("t/a/original", sealed=True)


async def test_without_a_key_files_are_stored_as_they_are() -> None:
    inner = MemoryStore()
    s = store(inner, "")
    await s.put("t/a/original", b"ATLSENC1 is only how this file starts", "text/plain")
    assert inner.objects["t/a/original"].startswith(b"ATLSENC1 is only")
    assert await s.get("t/a/original") == b"ATLSENC1 is only how this file starts"
    assert sealed.CHECK_KEY not in inner.objects


@pytest.mark.parametrize("key", ["short", base64.b64encode(b"x" * 16).decode(), "!!!!"])
def test_a_key_of_the_wrong_shape_is_refused_without_repeating_it(key: str) -> None:
    with pytest.raises(sealed.StorageKeyError) as caught:
        store(MemoryStore(), key)
    assert key not in str(caught.value)
