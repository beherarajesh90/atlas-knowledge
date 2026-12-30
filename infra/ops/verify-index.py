"""Check that a rebuilt search index holds each document's passages, on whichever engine is set.

Input, one per line:  <workspace id>|<document id>|<passages the database has>
ATLAS_INDEX_NAME says which index is looked at. With --delete, that index is removed instead.
It runs inside the stack, so no search engine has to be reachable from outside.
"""

import asyncio
import sys
import uuid

import httpx

from atlas.config import Settings, get_settings
from atlas.ingestion.runtime import make_index


def engine(settings: Settings, method: str, suffix: str = "") -> None:
    if settings.search_backend == "qdrant":
        url = f"{settings.qdrant_url.rstrip('/')}/collections/{settings.index_name}{suffix}"
        key = settings.qdrant_api_key
        httpx.request(method, url, headers={"api-key": key} if key else None, timeout=30)
    else:
        url = f"{settings.opensearch_url.rstrip('/')}/{settings.index_name}{suffix}"
        httpx.request(method, url, timeout=30)


async def main() -> int:
    settings = get_settings()
    if settings.index_name == "atlas-chunks-v1" and "--delete" in sys.argv:
        print("refusing to delete the live index")
        return 1
    if "--delete" in sys.argv:
        engine(settings, "DELETE")
        return 0
    if settings.search_backend != "qdrant":
        engine(settings, "POST", "/_refresh")  # OpenSearch shows writes a moment later
    index = make_index(settings, "")
    wanted = [line.strip().split("|") for line in sys.stdin if line.count("|") == 2]
    bad = 0
    for tenant, document, passages in wanted:
        found = await index.count_document(uuid.UUID(tenant), uuid.UUID(document))
        if found != int(passages):
            print(f"  differs {document}: {passages} in the database, {found} in the index")
            bad += 1
    total = sum(int(p) for _, _, p in wanted)
    print(f"documents checked in the index: {len(wanted)} ({total} passages), problems: {bad}")
    return 1 if bad else 0


raise SystemExit(asyncio.run(main()))
