"""Read every stored file named on stdin and compare its SHA-256 with the recorded one.

Input, one per line:  <storage key>|<content hash>
Uses the API's own storage code and settings, so ATLAS_STORAGE_* decides which store is read.
Prints a summary and exits non-zero if any file is missing or differs.
"""

import asyncio
import hashlib
import sys

from atlas.config import get_settings
from atlas.ingestion.sealed import SealedStore
from atlas.ingestion.storage import S3Store


async def main() -> int:
    settings = get_settings()
    store = SealedStore(
        S3Store(settings), settings.storage_encryption_key, settings.storage_encryption_old_keys
    )
    ok = bad = 0
    for line in sys.stdin:
        if "|" not in line:
            continue
        key, want = line.strip().split("|", 1)
        try:
            got = hashlib.sha256(await store.get(key)).hexdigest()
        except Exception as exc:  # noqa: BLE001 - a missing file is a result, not a crash
            print(f"  missing {key}: {type(exc).__name__}")
            bad += 1
            continue
        if got == want:
            ok += 1
        else:
            print(f"  differs {key}")
            bad += 1
    print(f"files read back and matching their recorded hash: {ok}, problems: {bad}")
    return 1 if bad else 0


raise SystemExit(asyncio.run(main()))
