"""Every version 1 router, mounted under /api/v1."""

from fastapi import APIRouter

from atlas.api.v1 import (
    admin,
    answers,
    api_keys,
    audit,
    certified,
    collections,
    connectors,
    directory,
    documents,
    feedback_loop,
    freshness,
    groups,
    identity,
    ingest,
    search,
    viewer,
)

router = APIRouter(prefix="/api/v1")
router.include_router(identity.router)
router.include_router(groups.router)
router.include_router(documents.router)
router.include_router(freshness.router)
router.include_router(collections.router)
router.include_router(directory.router)
router.include_router(audit.router)
router.include_router(ingest.router)
router.include_router(search.router)
router.include_router(answers.router)
router.include_router(admin.router)
router.include_router(viewer.router)
router.include_router(certified.router)
router.include_router(feedback_loop.router)
router.include_router(api_keys.router)
router.include_router(connectors.router)
