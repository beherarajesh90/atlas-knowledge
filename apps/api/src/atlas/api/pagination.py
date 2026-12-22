"""Opaque keyset cursors over (created_at, id), newest first."""

import base64
import uuid
from datetime import datetime

from atlas.errors import ProblemError


def encode_cursor(created_at: datetime, row_id: uuid.UUID) -> str:
    raw = f"{created_at.isoformat()}|{row_id}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def decode_cursor(cursor: str | None) -> tuple[datetime, uuid.UUID] | None:
    if not cursor:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        ts, row_id = raw.split("|", 1)
        return datetime.fromisoformat(ts), uuid.UUID(row_id)
    except ValueError:
        raise ProblemError(
            400, "invalid_cursor", "Invalid cursor", "Cursor is not valid."
        ) from None
