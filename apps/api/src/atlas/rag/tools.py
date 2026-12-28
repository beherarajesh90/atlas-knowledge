"""What the model may do in research mode: search, read on, list titles and calculate.

Every call that reads opens its own short transaction, checks that the caller still belongs
here, and applies the same document permissions as search. None of them changes anything.
"""

import ast
import operator
import re
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas.auth.deps import RequestContext
from atlas.authz import documents as acl_sql
from atlas.authz.membership import may_read_content
from atlas.config import Settings
from atlas.db.session import request_session
from atlas.ingestion.runtime import Runtime
from atlas.rag import scope as scoping
from atlas.rag.prompt import Source
from atlas.rag.retrieve import retrieve

TITLE_LIMIT = 20
QUERY_CHARS = 500
# How far `read_more` looks for text the model has not been shown yet.
REACH = 4


class AccessLost(Exception):
    """The caller was removed or lost the right to read content while the question ran."""


class Toolbox:
    def __init__(
        self,
        engine: AsyncEngine,
        rt: Runtime,
        ctx: RequestContext,
        settings: Settings,
        scope: scoping.Scope | None = None,
    ) -> None:
        self.engine, self.rt, self.ctx, self.settings = engine, rt, ctx, settings
        self.scope = scope

    async def _inside(self, db: AsyncSession, column: str) -> tuple[str, dict[str, object]]:
        """A condition that keeps `column` inside the scope and leaves out replaced documents,
        and its parameter. Resolved on each call, so it follows changes to collections,
        permissions and replacements. Needs `documents` as `d` in the query."""
        current = ""
        if self.scope is None or self.scope.document_id is None:
            current = f" AND NOT {acl_sql.REPLACED}"
        if self.scope is None:
            return current, {}
        scoped: dict[str, object] = {"scoped": await scoping.documents(db, self.scope)}
        return f"{current} AND {column} = ANY(:scoped)", scoped

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[AsyncSession]:
        async with request_session(
            self.engine, user_id=self.ctx.user_id, tenant_id=self.ctx.tenant_id
        ) as db:
            if not await may_read_content(db):
                raise AccessLost
            yield db

    async def check(self) -> None:
        """Raises `AccessLost` if the caller has lost their place."""
        async with self._session():
            pass

    async def search(self, query: str) -> list[Source]:
        async with self._session() as db:
            return await retrieve(
                db, self.rt, self.ctx, query[:QUERY_CHARS], self.settings, self.scope
            )

    async def read_more(self, passage: Source, held: list[Source]) -> list[Source]:
        """The next text before and after `passage` that the model has not been shown. Empty
        when there is none, and equally when the document is no longer the caller's to read."""
        async with self._session() as db:
            inside, scoped = await self._inside(db, "own.document_id")
            rows = (
                await db.execute(
                    text(
                        "SELECT near.id, near.ordinal - own.ordinal, near.section, near.page,"
                        " near.text, d.title"
                        " FROM chunks own JOIN documents d ON d.id = own.document_id"
                        " AND d.tenant_id = own.tenant_id"
                        " JOIN chunks near ON near.version_id = own.version_id"
                        " AND near.tenant_id = own.tenant_id"
                        " AND near.ordinal BETWEEN own.ordinal - :reach AND own.ordinal + :reach"
                        " WHERE own.id = :id AND own.tenant_id = app_tenant()"
                        " AND d.status = 'active' AND d.current_version_id = own.version_id"
                        " AND near.extraction IS DISTINCT FROM 'described'"
                        f" AND {acl_sql.CAN_READ}{inside}"
                        " ORDER BY near.ordinal"
                    ),
                    {"id": uuid.UUID(passage.chunk_id), "reach": REACH, **scoped},
                )
            ).all()
        shown = [s.text for s in held if s.document_id == passage.document_id]
        ids = {s.chunk_id for s in held}

        def unread(row: tuple) -> bool:  # type: ignore[type-arg]
            return str(row[0]) not in ids and not any(row[4] in body for body in shown)

        before = next((r for r in reversed(rows) if r[1] < 0 and unread(r)), None)
        after = next((r for r in rows if r[1] > 0 and unread(r)), None)
        return [
            Source(
                n=0,
                chunk_id=str(r[0]),
                document_id=passage.document_id,
                title=r[5],
                section=r[2],
                page=r[3],
                text=r[4],
                score=passage.score,
                similarity=passage.similarity,
                locator=passage.locator,
                review_overdue=passage.review_overdue,
            )
            for r in (before, after)
            if r is not None
        ]

    async def list_documents(
        self, words: str, limit: int = TITLE_LIMIT
    ) -> tuple[list[tuple[uuid.UUID, str]], bool]:
        """Titles that contain every word, and whether there are more than were returned."""
        patterns = [f"%{re.sub(r'([\\%_])', r'\\\1', w)}%" for w in words[:QUERY_CHARS].split()]
        async with self._session() as db:
            inside, scoped = await self._inside(db, "d.id")
            rows = (
                await db.execute(
                    text(
                        "SELECT d.id, d.title FROM documents d"
                        " WHERE d.tenant_id = app_tenant() AND d.status = 'active'"
                        " AND d.current_version_id IS NOT NULL"
                        " AND d.title ILIKE ALL(CAST(:patterns AS text[]))"
                        f" AND {acl_sql.CAN_READ}{inside} ORDER BY d.title, d.id LIMIT :limit"
                    ),
                    {"patterns": patterns, "limit": limit + 1, **scoped},
                )
            ).all()
        return [(r[0], r[1]) for r in rows[:limit]], len(rows) > limit


_OPERATORS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_FUNCTIONS: dict[str, Callable[[list[float]], float]] = {"min": min, "max": max}
MAX_EXPRESSION = 200
MAX_VALUE = 1e15


def _value(node: ast.expr) -> float:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        result = float(node.value)  # type: ignore[arg-type]
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.UAdd | ast.USub):
        result = _value(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
    elif isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        right = _value(node.right)
        if isinstance(node.op, ast.Div) and right == 0:
            raise ValueError("division by zero")
        result = _OPERATORS[type(node.op)](_value(node.left), right)
    elif (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _FUNCTIONS
        and node.args
        and not node.keywords
    ):
        result = _FUNCTIONS[node.func.id]([_value(a) for a in node.args])
    else:
        raise ValueError("only numbers, + - * /, brackets, min and max")
    if not abs(result) <= MAX_VALUE:
        raise ValueError("the number is too large")
    return result


def calculate(expression: str) -> str:
    """Arithmetic only. The expression is read as a syntax tree and never executed."""
    if len(expression) > MAX_EXPRESSION:
        raise ValueError("the expression is too long")
    # The expression is shown as a worked figure, so it can't carry a comment or other words.
    if not re.fullmatch(r"[0-9\s.,+\-*/()minaxe]*", expression):
        raise ValueError("only numbers, + - * /, brackets, min and max")
    thousands = r"(?<=\d),(?=\d{3}(?!\d))"  # 1,200
    if re.search(r"\b(min|max)\s*\(", expression):
        # Inside min and max a comma separates numbers, so 25,350 could mean two things.
        if re.search(thousands, expression):
            raise ValueError("put a space after each comma and write numbers without separators")
        plain = expression
    else:
        plain = re.sub(thousands, "", expression)
    try:
        tree = ast.parse(plain.strip(), mode="eval")
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise ValueError("not an arithmetic expression") from exc
    value = _value(tree.body)
    shown = f"{value:.6f}".rstrip("0").rstrip(".")
    if shown in ("0", "-0"):
        return f"{value:.6g}" if value else "0"
    return shown
