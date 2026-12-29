"""Usage records, cost estimates and per-user and per-workspace limits.

A row is reserved in the same transaction that starts an answer, under a lock per user, so two
simultaneous questions cannot both slip under the hourly limit. The row holds no text. It is
finished when the answer is saved, or marked cancelled or failed, so every attempt that reached
the model has a record.

Limits live in Postgres rather than Redis on purpose: Postgres is already required for every
request, so there is no second system whose outage changes what is enforced. The workspace-wide
daily budget is not locked, so a burst of simultaneous questions can pass it by a few.
"""

import json
import math
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas.config import Settings
from atlas.errors import ProblemError
from atlas.rag.llm import Usage

DEFAULT_PER_USER_HOUR = 60
DEFAULT_PER_TENANT_DAY = 2000
CHARS_PER_TOKEN = 3


@dataclass(frozen=True)
class Limits:
    per_user_hour: int = DEFAULT_PER_USER_HOUR
    per_tenant_day: int = DEFAULT_PER_TENANT_DAY
    model: str | None = None  # the workspace's chosen model, if any
    retry_refusals: bool = False  # ask the server's larger model when the first can't answer


@dataclass(frozen=True)
class Pricing:
    """Where a cost comes from when the provider does not report one."""

    provider: str = "fake"
    per_million: dict[str, tuple[float, float]] = field(default_factory=dict)  # model -> in, out


def pricing_from(settings: Settings) -> Pricing:
    try:
        raw = json.loads(settings.llm_prices or "{}")
        table = {str(k): (float(v[0]), float(v[1])) for k, v in raw.items()}
    except (ValueError, TypeError, IndexError, AttributeError):
        table = {}
    return Pricing(provider=settings.llm_provider, per_million=table)


def allowed_models(settings: Settings) -> list[str]:
    extra = [m.strip() for m in settings.llm_allowed_models.split(",") if m.strip()]
    return list(dict.fromkeys([settings.llm_model, *extra]))


def estimate_tokens(chars: int) -> int:
    return max(1, math.ceil(chars / CHARS_PER_TOKEN)) if chars else 0


def cost_of(pricing: Pricing, model: str, usage: Usage) -> tuple[float | None, str]:
    """(dollars, where the figure came from). Local and test models cost nothing to call."""
    if model == "none":
        return 0.0, "local"  # no model was called, so nothing was spent
    if usage.cost is not None:
        return usage.cost, "provider"
    if pricing.provider in ("ollama", "fake"):
        return 0.0, "local"
    price = pricing.per_million.get(model)
    if price and usage.prompt_tokens is not None and usage.completion_tokens is not None:
        return (usage.prompt_tokens * price[0] + usage.completion_tokens * price[1]) / 1e6, (
            "price_table"
        )
    return None, "unknown"


async def load_limits(db: AsyncSession) -> Limits:
    row = (
        await db.execute(
            text(
                "SELECT answers_per_user_hour, answers_per_tenant_day, answer_model,"
                " retry_refusals FROM tenant_settings WHERE tenant_id = app_tenant()"
            )
        )
    ).first()
    return Limits() if row is None else Limits(row[0], row[1], row[2], row[3])


def strong_model(settings: Settings) -> str | None:
    """The larger model for refused questions, if the server has one that may be used."""
    name = settings.llm_strong_model.strip()
    return name if name and name in allowed_models(settings) else None


def _wait_words(seconds: int) -> str:
    if seconds < 90:
        return f"{seconds} seconds"
    minutes = round(seconds / 60)
    if minutes < 90:
        return f"about {minutes} minutes"
    hours = round(seconds / 3600)
    return f"about {hours} hours"


def rate_limited(seconds: int, what: str) -> ProblemError:
    seconds = max(1, seconds)
    return ProblemError(
        429,
        "rate_limited",
        "Too many questions",
        f"{what} Try again in {_wait_words(seconds)}.",
        headers={"Retry-After": str(seconds)},
    )


async def _wait_for_slot(
    db: AsyncSession, where: str, window: timedelta, limit: int, params: dict[str, object]
) -> int | None:
    """None when under the limit, otherwise seconds until the oldest counted event ages out."""
    row = (
        await db.execute(
            text(
                "SELECT count(*), EXTRACT(EPOCH FROM (min(created_at) + CAST(:w AS interval)"
                " - now())) FROM (SELECT created_at FROM usage_events WHERE "
                f"{where} AND created_at > now() - CAST(:w AS interval)"
                " ORDER BY created_at DESC LIMIT :n) recent"
            ),
            {**params, "w": window, "n": limit},
        )
    ).one()
    if row[0] < limit:
        return None
    return int(math.ceil(float(row[1] or 1)))


async def check_limits(db: AsyncSession, limits: Limits) -> None:
    """Raise 429 when over a limit, without recording anything."""
    wait = await _wait_for_slot(
        db,
        "tenant_id = app_tenant() AND user_id = app_user()",
        timedelta(hours=1),
        limits.per_user_hour,
        {},
    )
    if wait is not None:
        raise rate_limited(
            wait,
            (
                f"You can ask {limits.per_user_hour} "
                f"{'question' if limits.per_user_hour == 1 else 'questions'} an hour."
            ),
        )
    wait = await _wait_for_slot(
        db, "tenant_id = app_tenant()", timedelta(days=1), limits.per_tenant_day, {}
    )
    if wait is not None:
        raise rate_limited(wait, "This workspace reached its daily question limit.")


async def reserve(db: AsyncSession, limits: Limits, kind: str = "answer") -> uuid.UUID:
    """Check the limits and record the start of an answer. Raises 429 when over a limit."""
    await db.execute(
        text(
            "SELECT pg_advisory_xact_lock(hashtextextended('usage:' || app_tenant()::text"
            " || ':' || app_user()::text, 0))"
        )
    )
    await check_limits(db, limits)
    row = (
        await db.execute(
            text(
                "INSERT INTO usage_events (tenant_id, user_id, kind)"
                " VALUES (app_tenant(), app_user(), :kind) RETURNING id"
            ),
            {"kind": kind},
        )
    ).one()
    return uuid.UUID(str(row[0]))


async def finish(
    db: AsyncSession,
    usage_id: uuid.UUID,
    *,
    status: str,
    model: str,
    usage: Usage,
    estimated: bool,
    cost: float | None,
    cost_source: str,
    latency_ms: int,
) -> None:
    await db.execute(
        text(
            "UPDATE usage_events SET status = :s, model = :m, prompt_tokens = :pt,"
            " completion_tokens = :ct, tokens_estimated = :est, cost_usd = :cost,"
            " cost_source = :src, latency_ms = :ms WHERE id = :id"
        ),
        {
            "s": status,
            "m": model,
            "pt": usage.prompt_tokens,
            "ct": usage.completion_tokens,
            "est": estimated,
            "cost": cost,
            "src": cost_source,
            "ms": latency_ms,
            "id": usage_id,
        },
    )


async def prune(engine: AsyncEngine, retention_days: int, *, now: datetime | None = None) -> int:
    """Delete usage rows older than the retention period. Returns how many went. 0 days keeps all.

    The app role cannot delete usage rows, so this goes through one narrow database function that
    takes only a cutoff time.
    """
    if retention_days <= 0:
        return 0
    cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
    async with engine.begin() as conn:
        row = await conn.execute(text("SELECT atlas_prune_usage(:cutoff)"), {"cutoff": cutoff})
        return int(row.scalar_one())
