"""Workspace administration: usage and cost, settings, feedback and stored evaluation runs."""

import json
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas import holds, quotas
from atlas.api.pagination import decode_cursor, encode_cursor
from atlas.audit import audit_in
from atlas.auth.deps import DB, RequestContext, get_context
from atlas.authz.policy import (
    can_manage_settings,
    can_view_document_metadata_admin,
    can_view_quality,
    can_view_usage,
)
from atlas.config import Settings, get_settings
from atlas.errors import ProblemError, forbidden, not_found
from atlas.rag.vision import vision_destination, vision_info
from atlas.usage import (
    DEFAULT_PER_TENANT_DAY,
    DEFAULT_PER_USER_HOUR,
    allowed_models,
    strong_model,
)

router = APIRouter(prefix="/admin", tags=["admin"])


# ---- usage -----------------------------------------------------------------------------------


class UsageTotals(BaseModel):
    questions: int
    answered: int
    abstained: int
    failed: int
    cancelled: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    unpriced: int  # calls whose cost is unknown, so cost_usd is a lower bound when above zero
    estimated: int  # calls whose token counts were estimated


class UsageDay(BaseModel):
    day: str
    questions: int
    cost_usd: float


class UsageModel(BaseModel):
    model: str
    questions: int
    cost_usd: float
    median_latency_ms: int | None


class UsageKind(BaseModel):
    kind: str  # "answer", "research" or "certified"
    questions: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float


class UsageUser(BaseModel):
    email: str
    questions: int
    cost_usd: float


class UsageOut(BaseModel):
    days: int
    totals: UsageTotals
    by_day: list[UsageDay]
    by_model: list[UsageModel]
    by_kind: list[UsageKind]
    by_user: list[UsageUser]


@router.get("/usage", response_model=UsageOut)
async def usage(
    days: int = Query(30, ge=1, le=365),
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> UsageOut:
    if not can_view_usage(ctx.role):
        raise forbidden()
    since = "created_at > now() - make_interval(days => :d)"
    t = (
        await db.execute(
            text(
                "SELECT count(*), count(*) FILTER (WHERE status IN ('complete', 'ungrounded')),"
                " count(*) FILTER (WHERE status = 'abstained'),"
                " count(*) FILTER (WHERE status = 'failed'),"
                " count(*) FILTER (WHERE status IN ('cancelled', 'started')),"
                " COALESCE(sum(prompt_tokens), 0), COALESCE(sum(completion_tokens), 0),"
                " COALESCE(sum(cost_usd), 0), count(*) FILTER (WHERE cost_source = 'unknown'),"
                " count(*) FILTER (WHERE tokens_estimated)"
                f" FROM usage_events WHERE tenant_id = app_tenant() AND {since}"
            ),
            {"d": days},
        )
    ).one()
    by_day = (
        await db.execute(
            text(
                "SELECT to_char(date_trunc('day', created_at), 'YYYY-MM-DD'), count(*),"
                " COALESCE(sum(cost_usd), 0) FROM usage_events"
                f" WHERE tenant_id = app_tenant() AND {since} GROUP BY 1 ORDER BY 1"
            ),
            {"d": days},
        )
    ).all()
    by_model = (
        await db.execute(
            text(
                "SELECT COALESCE(model, 'unknown'), count(*), COALESCE(sum(cost_usd), 0),"
                " percentile_disc(0.5) WITHIN GROUP (ORDER BY latency_ms) FROM usage_events"
                f" WHERE tenant_id = app_tenant() AND {since} AND model IS DISTINCT FROM 'none'"
                " GROUP BY 1 ORDER BY 2 DESC"
            ),
            {"d": days},
        )
    ).all()
    by_user = (
        await db.execute(
            text(
                "SELECT u.email, count(*), COALESCE(sum(e.cost_usd), 0) FROM usage_events e"
                " JOIN users u ON u.id = e.user_id"
                f" WHERE e.tenant_id = app_tenant() AND e.{since} GROUP BY u.email"
                " ORDER BY 2 DESC LIMIT 10"
            ),
            {"d": days},
        )
    ).all()
    by_kind = (
        await db.execute(
            text(
                "SELECT kind, count(*), COALESCE(sum(prompt_tokens), 0),"
                " COALESCE(sum(completion_tokens), 0), COALESCE(sum(cost_usd), 0)"
                f" FROM usage_events WHERE tenant_id = app_tenant() AND {since}"
                " GROUP BY kind ORDER BY kind"
            ),
            {"d": days},
        )
    ).all()
    return UsageOut(
        days=days,
        by_kind=[
            UsageKind(
                kind=r[0],
                questions=r[1],
                prompt_tokens=int(r[2]),
                completion_tokens=int(r[3]),
                cost_usd=float(r[4]),
            )
            for r in by_kind
        ],
        totals=UsageTotals(
            questions=t[0],
            answered=t[1],
            abstained=t[2],
            failed=t[3],
            cancelled=t[4],
            prompt_tokens=int(t[5]),
            completion_tokens=int(t[6]),
            cost_usd=float(t[7]),
            unpriced=t[8],
            estimated=t[9],
        ),
        by_day=[UsageDay(day=r[0], questions=r[1], cost_usd=float(r[2])) for r in by_day],
        by_model=[
            UsageModel(model=r[0], questions=r[1], cost_usd=float(r[2]), median_latency_ms=r[3])
            for r in by_model
        ],
        by_user=[UsageUser(email=r[0], questions=r[1], cost_usd=float(r[2])) for r in by_user],
    )


# ---- settings --------------------------------------------------------------------------------


class SettingsOut(BaseModel):
    answers_per_user_hour: int
    answers_per_tenant_day: int
    answer_model: str | None
    default_model: str
    available_models: list[str]
    provider: str
    provider_host: str  # host only, never the full address or the key
    key_configured: bool
    # Descriptions of charts and diagrams by a vision model. Off until an admin turns it on.
    describe_images: bool = False
    # True when the switch was on but the server's vision model or address has changed since an
    # admin confirmed it, so it is off until someone confirms again.
    describe_images_needs_confirmation: bool = False
    describe_images_per_day: int = 200
    vision_model: str | None = None  # None: no vision model is configured, so it cannot be on
    vision_where: str | None = None  # "local" or "hosted"
    vision_host: str | None = None
    # Research mode. `research_available` is the server's switch; `research_enabled` is this
    # workspace's. The limits apply to one question and can't pass the server's ceilings.
    research_available: bool = True
    research_enabled: bool = False
    research_max_calls: int = 6
    research_max_seconds: int = 60
    research_max_tokens: int = 60_000
    research_ceiling_calls: int = 12
    research_ceiling_seconds: int = 180
    research_ceiling_tokens: int = 150_000
    # Keep questions that got "I couldn't find that", without the asker's name, for 90 days.
    collect_gaps: bool = False
    # Members may make keys for tools of theirs, which then read documents outside Atlas.
    allow_api_keys: bool = False
    # Ask the server's larger model when the chosen one says it can't answer.
    retry_refusals: bool = False
    strong_model: str | None = None  # None: the server has none, so the switch does nothing
    # What the workspace may store, and what it stores now.
    max_documents: int = quotas.DEFAULT_DOCUMENTS
    max_storage_mb: int = quotas.DEFAULT_STORAGE_MB
    documents_used: int = 0
    storage_used_mb: int = 0
    # A deleted document is removed for good after this many days.
    purge_after_days: int = 7
    # Conversations not used for this many days are deleted. 0 keeps them.
    retention_days: int = 0
    # A legal hold on the whole workspace: nothing is purged or removed by age.
    held: bool = False


class SettingsIn(BaseModel):
    answers_per_user_hour: int = Field(ge=1, le=10000)
    answers_per_tenant_day: int = Field(ge=1, le=1_000_000)
    answer_model: str | None = Field(default=None, max_length=200)
    # Left out means unchanged. Turning descriptions on needs `confirm_pictures_are_sent`, which
    # the screen sets only after showing where the pictures go.
    describe_images: bool | None = None
    describe_images_per_day: int | None = Field(default=None, ge=1, le=100_000)
    confirm_pictures_are_sent: bool = False
    # Left out means unchanged.
    research_enabled: bool | None = None
    research_max_calls: int | None = Field(default=None, ge=1)
    research_max_seconds: int | None = Field(default=None, ge=5)
    research_max_tokens: int | None = Field(default=None, ge=25_000)
    collect_gaps: bool | None = None
    allow_api_keys: bool | None = None
    retry_refusals: bool | None = None
    max_documents: int | None = Field(default=None, ge=1, le=1_000_000)
    max_storage_mb: int | None = Field(default=None, ge=1, le=10_000_000)
    purge_after_days: int | None = Field(default=None, ge=1, le=3650)
    retention_days: int | None = Field(default=None, ge=0, le=3650)
    held: bool | None = None


async def _settings_out(db: AsyncSession, settings: Settings) -> SettingsOut:
    row = (
        await db.execute(
            text(
                "SELECT answers_per_user_hour, answers_per_tenant_day, answer_model,"
                " describe_images, describe_images_per_day, describe_images_to,"
                " research_enabled, research_max_calls, research_max_seconds,"
                " research_max_tokens, collect_gaps, allow_api_keys, retry_refusals,"
                " purge_after_days, retention_days, held_at IS NOT NULL,"
                " max_documents, max_storage_mb"
                " FROM tenant_settings WHERE tenant_id = app_tenant()"
            )
        )
    ).first()
    (
        per_hour,
        per_day,
        model,
        describe,
        describe_day,
        confirmed_to,
        research_on,
        research_calls,
        research_seconds,
        research_tokens,
        collect,
        keys,
        retry,
        purge_after,
        retention,
        held,
        max_documents,
        max_storage_mb,
    ) = row or (
        DEFAULT_PER_USER_HOUR,
        DEFAULT_PER_TENANT_DAY,
        None,
        False,
        200,
        None,
        False,
        6,
        60,
        60_000,
        False,
        False,
        False,
        7,
        0,
        False,
        quotas.DEFAULT_DOCUMENTS,
        quotas.DEFAULT_STORAGE_MB,
    )
    documents_used, bytes_used = await quotas.used(db)
    vision = vision_info(settings)
    confirmed = bool(describe) and confirmed_to == vision_destination(settings)
    return SettingsOut(
        answers_per_user_hour=per_hour,
        answers_per_tenant_day=per_day,
        answer_model=model,
        default_model=settings.llm_model,
        available_models=allowed_models(settings),
        provider=settings.llm_provider,
        provider_host=urlparse(settings.llm_base_url).netloc,
        key_configured=bool(settings.llm_remote_api_key),
        # Without a vision model the switch is shown as off whatever is stored.
        describe_images=confirmed and vision is not None,
        describe_images_needs_confirmation=bool(describe) and not confirmed and vision is not None,
        describe_images_per_day=describe_day,
        vision_model=vision[0] if vision else None,
        vision_where=vision[1] if vision else None,
        vision_host=vision[2] if vision else None,
        research_available=settings.research_enabled,
        research_enabled=research_on,
        research_max_calls=min(research_calls, settings.research_ceiling_calls),
        research_max_seconds=min(research_seconds, settings.research_ceiling_seconds),
        research_max_tokens=min(research_tokens, settings.research_ceiling_tokens),
        research_ceiling_calls=settings.research_ceiling_calls,
        research_ceiling_seconds=settings.research_ceiling_seconds,
        research_ceiling_tokens=settings.research_ceiling_tokens,
        collect_gaps=collect,
        allow_api_keys=keys,
        retry_refusals=retry,
        strong_model=strong_model(settings),
        purge_after_days=purge_after,
        retention_days=retention,
        held=held,
        max_documents=max_documents,
        max_storage_mb=max_storage_mb,
        documents_used=documents_used,
        storage_used_mb=-(-bytes_used // (1024 * 1024)),
    )


@router.get("/settings", response_model=SettingsOut)
async def get_workspace_settings(
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
    settings: Settings = Depends(get_settings),
) -> SettingsOut:
    if not can_manage_settings(ctx.role):
        raise forbidden()
    return await _settings_out(db, settings)


@router.put("/settings", response_model=SettingsOut)
async def update_workspace_settings(
    body: SettingsIn,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
    settings: Settings = Depends(get_settings),
) -> SettingsOut:
    if not can_manage_settings(ctx.role):
        raise forbidden()
    model = body.answer_model or None
    if model is not None and model not in allowed_models(settings):
        raise ProblemError(
            422, "model_not_allowed", "Model not allowed", "Choose one of the listed models."
        )
    await holds.exclude(db)  # so nothing changes between reading these and writing them
    before = await _settings_out(db, settings)
    describe = before.describe_images if body.describe_images is None else body.describe_images
    describe_day = body.describe_images_per_day or before.describe_images_per_day
    if describe and not before.describe_images:
        if before.vision_model is None:
            raise ProblemError(
                422,
                "vision_not_configured",
                "No vision model",
                "No vision model is set up on this server, so pictures cannot be described.",
            )
        if not body.confirm_pictures_are_sent:
            raise ProblemError(
                422,
                "confirmation_required",
                "Confirm first",
                "Turning this on sends pictures from uploaded files to the vision model."
                " Confirm that this is allowed.",
            )
    research: dict[str, object] = {}
    for name, ceiling in (
        ("research_enabled", None),
        ("research_max_calls", settings.research_ceiling_calls),
        ("research_max_seconds", settings.research_ceiling_seconds),
        ("research_max_tokens", settings.research_ceiling_tokens),
    ):
        value = getattr(body, name)
        if value is not None and ceiling is not None and value > ceiling:
            raise ProblemError(
                422,
                "above_ceiling",
                "Over the server's limit",
                f"This server allows at most {ceiling} for that.",
            )
        research[name] = getattr(before, name) if value is None else value
    collect = before.collect_gaps if body.collect_gaps is None else body.collect_gaps
    keys = before.allow_api_keys if body.allow_api_keys is None else body.allow_api_keys
    retry = before.retry_refusals if body.retry_refusals is None else body.retry_refusals
    purge_after = body.purge_after_days or before.purge_after_days
    retention = before.retention_days if body.retention_days is None else body.retention_days
    held = before.held if body.held is None else body.held
    max_documents = body.max_documents or before.max_documents
    max_storage_mb = body.max_storage_mb or before.max_storage_mb
    await db.execute(
        text(
            "INSERT INTO tenant_settings (tenant_id, answers_per_user_hour,"
            " answers_per_tenant_day, answer_model, describe_images, describe_images_to,"
            " describe_images_per_day, research_enabled, research_max_calls,"
            " research_max_seconds, research_max_tokens, collect_gaps, allow_api_keys,"
            " retry_refusals, purge_after_days, retention_days, held_at, max_documents,"
            " max_storage_mb, updated_by)"
            " VALUES (app_tenant(), :h, :d, :m, :i, :to, :n, :research_enabled,"
            " :research_max_calls, :research_max_seconds, :research_max_tokens, :collect,"
            " :keys, :retry, :purge_after, :retention, CASE WHEN :held THEN now() END,"
            " :max_documents, :max_storage_mb, app_user())"
            " ON CONFLICT (tenant_id) DO UPDATE SET"
            " answers_per_user_hour = :h, answers_per_tenant_day = :d, answer_model = :m,"
            " describe_images = :i, describe_images_to = :to, describe_images_per_day = :n,"
            " research_enabled = :research_enabled, research_max_calls = :research_max_calls,"
            " research_max_seconds = :research_max_seconds,"
            " research_max_tokens = :research_max_tokens, collect_gaps = :collect,"
            " allow_api_keys = :keys, retry_refusals = :retry,"
            " purge_after_days = :purge_after, retention_days = :retention,"
            " max_documents = :max_documents, max_storage_mb = :max_storage_mb,"
            " held_at = CASE WHEN :held THEN coalesce(tenant_settings.held_at, now()) END,"
            " updated_by = app_user(), updated_at = now()"
        ),
        {
            "h": body.answers_per_user_hour,
            "d": body.answers_per_tenant_day,
            "m": model,
            "i": describe,
            # The confirmed destination is the one in force when the switch is on.
            "to": vision_destination(settings) if describe else None,
            "n": describe_day,
            "collect": collect,
            "keys": keys,
            "retry": retry,
            "purge_after": purge_after,
            "retention": retention,
            "held": held,
            "max_documents": max_documents,
            "max_storage_mb": max_storage_mb,
            **research,
        },
    )
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="settings.update",
        resource_type="settings",
        correlation_id=ctx.request_id,
        detail={
            "before": {
                "answers_per_user_hour": before.answers_per_user_hour,
                "answers_per_tenant_day": before.answers_per_tenant_day,
                "answer_model": before.answer_model,
                "describe_images": before.describe_images,
                "describe_images_per_day": before.describe_images_per_day,
                "collect_gaps": before.collect_gaps,
                "allow_api_keys": before.allow_api_keys,
                "retry_refusals": before.retry_refusals,
                "purge_after_days": before.purge_after_days,
                "retention_days": before.retention_days,
                "held": before.held,
                "max_documents": before.max_documents,
                "max_storage_mb": before.max_storage_mb,
                **{name: getattr(before, name) for name in research},
            },
            "after": {
                "answers_per_user_hour": body.answers_per_user_hour,
                "answers_per_tenant_day": body.answers_per_tenant_day,
                "answer_model": model,
                "describe_images": describe,
                "describe_images_per_day": describe_day,
                "collect_gaps": collect,
                "allow_api_keys": keys,
                "retry_refusals": retry,
                "purge_after_days": purge_after,
                "retention_days": retention,
                "held": held,
                "max_documents": max_documents,
                "max_storage_mb": max_storage_mb,
                **research,
            },
            # Said in the record, so it is clear where pictures went when an admin turned it on.
            "pictures_go_to": (
                {"model": before.vision_model, "where": before.vision_where}
                if describe and before.vision_model
                else None
            ),
        },
    )
    return await _settings_out(db, settings)


# ---- deletion --------------------------------------------------------------------------------


class WaitingDocument(BaseModel):
    id: uuid.UUID
    title: str
    deleted_at: datetime | None
    purge_from: datetime | None  # None: it goes at once
    held: bool  # by its own hold or the workspace's
    own_hold: bool


class PurgeRecord(BaseModel):
    document_id: uuid.UUID
    deleted_at: datetime | None
    tried_at: datetime
    checked: bool  # nothing of the document was found afterwards
    problem: str | None
    attempts: int


class DeletionsOut(BaseModel):
    waiting: list[WaitingDocument]
    more_waiting: bool = False
    records: list[PurgeRecord]


@router.get("/deletions", response_model=DeletionsOut)
async def deletions(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> DeletionsOut:
    """Deleted documents still to be purged, and what came of the purges so far."""
    if not can_view_document_metadata_admin(ctx.role):
        raise forbidden()
    waiting = (
        await db.execute(
            text(
                "SELECT d.id, d.title, d.deleted_at, CASE WHEN d.purge_requested_at IS NULL THEN"
                " d.deleted_at + make_interval(days => coalesce((SELECT purge_after_days FROM"
                " tenant_settings s WHERE s.tenant_id = d.tenant_id), 7)) END,"
                " d.held_at IS NOT NULL OR EXISTS (SELECT 1 FROM tenant_settings s"
                " WHERE s.tenant_id = d.tenant_id AND s.held_at IS NOT NULL),"
                " d.held_at IS NOT NULL"
                " FROM documents d WHERE d.tenant_id = app_tenant() AND d.status = 'deleted'"
                " AND d.purged_at IS NULL ORDER BY d.deleted_at, d.id LIMIT 201"
            )
        )
    ).all()
    records = (
        await db.execute(
            text(
                "SELECT document_id, deleted_at, tried_at, checked, problem, attempts"
                " FROM purge_records WHERE tenant_id = app_tenant()"
                " ORDER BY tried_at DESC LIMIT 200"
            )
        )
    ).all()
    return DeletionsOut(
        waiting=[
            WaitingDocument(
                id=r[0], title=r[1], deleted_at=r[2], purge_from=r[3], held=r[4], own_hold=r[5]
            )
            for r in waiting[:200]
        ],
        more_waiting=len(waiting) > 200,
        records=[
            PurgeRecord(
                document_id=r[0],
                deleted_at=r[1],
                tried_at=r[2],
                checked=r[3],
                problem=r[4],
                attempts=r[5],
            )
            for r in records
        ],
    )


# ---- feedback --------------------------------------------------------------------------------


class FeedbackItem(BaseModel):
    message_id: uuid.UUID
    rating: int
    reason: str | None
    comment: str | None
    model: str | None
    prompt_version: str | None
    created_at: datetime


class FeedbackSummary(BaseModel):
    up: int
    down: int
    by_reason: dict[str, int]
    by_model: dict[str, dict[str, int]]


class FeedbackPage(BaseModel):
    summary: FeedbackSummary
    items: list[FeedbackItem]
    next_cursor: str | None


@router.get("/feedback", response_model=FeedbackPage)
async def feedback(
    limit: int = Query(30, ge=1, le=100),
    cursor: str | None = None,
    ctx: RequestContext = Depends(get_context),
    db: AsyncSession = DB,
) -> FeedbackPage:
    """Ratings with their reasons. The question and the answer are never part of this."""
    if not can_view_quality(ctx.role):
        raise forbidden()
    totals = (
        await db.execute(
            text(
                "SELECT COALESCE(model, 'unknown'), rating, COALESCE(reason, ''), count(*)"
                " FROM message_feedback WHERE tenant_id = app_tenant() GROUP BY 1, 2, 3"
            )
        )
    ).all()
    up = sum(r[3] for r in totals if r[1] == 1)
    down = sum(r[3] for r in totals if r[1] == -1)
    by_reason: dict[str, int] = {}
    by_model: dict[str, dict[str, int]] = {}
    for model, rating, reason, n in totals:
        slot = by_model.setdefault(model, {"up": 0, "down": 0})
        slot["up" if rating == 1 else "down"] += n
        if rating == -1 and reason:
            by_reason[reason] = by_reason.get(reason, 0) + n
    params: dict[str, object] = {"n": limit + 1}
    cond = "tenant_id = app_tenant()"
    after = decode_cursor(cursor)
    if after:
        cond += " AND (created_at, message_id) < (:ts, :cid)"
        params.update(ts=after[0], cid=after[1])
    rows = (
        await db.execute(
            text(
                "SELECT message_id, rating, reason, comment, model, prompt_version, created_at"
                f" FROM message_feedback WHERE {cond}"
                " ORDER BY created_at DESC, message_id DESC LIMIT :n"
            ),
            params,
        )
    ).all()
    items = [
        FeedbackItem(
            message_id=r[0],
            rating=r[1],
            reason=r[2],
            comment=r[3],
            model=r[4],
            prompt_version=r[5],
            created_at=r[6],
        )
        for r in rows[:limit]
    ]
    nxt = encode_cursor(items[-1].created_at, items[-1].message_id) if len(rows) > limit else None
    return FeedbackPage(
        summary=FeedbackSummary(up=up, down=down, by_reason=by_reason, by_model=by_model),
        items=items,
        next_cursor=nxt,
    )


# ---- evaluation runs -------------------------------------------------------------------------

MAX_RUN_BYTES = 2_000_000
MAX_RUN_CASES = 500


class EvalRunIn(BaseModel):
    dataset: str = Field(min_length=1, max_length=100)
    dataset_hash: str | None = Field(default=None, max_length=100)
    label: str = Field(default="", max_length=200)
    model: str | None = Field(default=None, max_length=200)
    prompt_version: str | None = Field(default=None, max_length=50)
    answer_min_similarity: float | None = None
    git_commit: str | None = Field(default=None, max_length=64)
    summary: dict[str, Any]
    cases: list[dict[str, Any]] = Field(max_length=MAX_RUN_CASES)


class EvalRunOut(BaseModel):
    id: uuid.UUID
    created_at: datetime
    dataset: str
    dataset_hash: str | None
    label: str
    model: str | None
    prompt_version: str | None
    answer_min_similarity: float | None
    git_commit: str | None
    summary: dict[str, Any]


class EvalRunDetail(EvalRunOut):
    cases: list[dict[str, Any]]


_RUN_COLS = (
    "id, created_at, dataset, dataset_hash, label, model, prompt_version,"
    " answer_min_similarity, git_commit, summary"
)


def _run(r: Any) -> EvalRunOut:
    return EvalRunOut(
        id=r[0],
        created_at=r[1],
        dataset=r[2],
        dataset_hash=r[3],
        label=r[4],
        model=r[5],
        prompt_version=r[6],
        answer_min_similarity=r[7],
        git_commit=r[8],
        summary=r[9],
    )


@router.post("/eval-runs", response_model=EvalRunOut, status_code=201)
async def create_eval_run(
    body: EvalRunIn, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> EvalRunOut:
    if not can_view_quality(ctx.role):
        raise forbidden()
    if len(json.dumps(body.model_dump())) > MAX_RUN_BYTES:
        raise ProblemError(413, "too_large", "Too large", "That run is too large to store.")
    row = (
        await db.execute(
            text(
                "INSERT INTO eval_runs (tenant_id, created_by, dataset, dataset_hash, label, model,"
                " prompt_version, answer_min_similarity, git_commit, summary, cases) VALUES"
                " (app_tenant(), app_user(), :ds, :dh, :label, :model, :pv, :sim, :git,"
                " CAST(:summary AS jsonb), CAST(:cases AS jsonb)) RETURNING " + _RUN_COLS
            ),
            {
                "ds": body.dataset,
                "dh": body.dataset_hash,
                "label": body.label,
                "model": body.model,
                "pv": body.prompt_version,
                "sim": body.answer_min_similarity,
                "git": body.git_commit,
                "summary": json.dumps(body.summary),
                "cases": json.dumps(body.cases),
            },
        )
    ).one()
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="eval_run.create",
        resource_type="eval_run",
        resource_id=str(row[0]),
        correlation_id=ctx.request_id,
        detail={"dataset": body.dataset, "model": body.model, "cases": len(body.cases)},
    )
    return _run(row)


@router.get("/eval-runs", response_model=list[EvalRunOut])
async def list_eval_runs(
    ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> list[EvalRunOut]:
    if not can_view_quality(ctx.role):
        raise forbidden()
    rows = (
        await db.execute(
            text(
                f"SELECT {_RUN_COLS} FROM eval_runs WHERE tenant_id = app_tenant()"
                " ORDER BY created_at DESC LIMIT 100"
            )
        )
    ).all()
    return [_run(r) for r in rows]


@router.get("/eval-runs/{run_id}", response_model=EvalRunDetail)
async def get_eval_run(
    run_id: uuid.UUID, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> EvalRunDetail:
    if not can_view_quality(ctx.role):
        raise forbidden()
    row = (
        await db.execute(
            text(f"SELECT {_RUN_COLS}, cases FROM eval_runs WHERE id = :i"), {"i": run_id}
        )
    ).first()
    if row is None:
        raise not_found("evaluation run")
    return EvalRunDetail(**_run(row).model_dump(), cases=row[10])


@router.delete("/eval-runs/{run_id}", status_code=204)
async def delete_eval_run(
    run_id: uuid.UUID, ctx: RequestContext = Depends(get_context), db: AsyncSession = DB
) -> None:
    if not can_view_quality(ctx.role):
        raise forbidden()
    done = (
        await db.execute(text("DELETE FROM eval_runs WHERE id = :i RETURNING id"), {"i": run_id})
    ).first()
    if done is None:
        raise not_found("evaluation run")
    await audit_in(
        db,
        tenant_id=ctx.tenant_id,
        actor_id=ctx.user_id,
        action="eval_run.delete",
        resource_type="eval_run",
        resource_id=str(run_id),
        correlation_id=ctx.request_id,
    )
