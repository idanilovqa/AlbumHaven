"""When an action asks the person to confirm it is them again."""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi.responses import JSONResponse

CONFIRMATION_LASTS = timedelta(minutes=10)


class IdentityConfirmationRequired(PermissionError):
    """The session is live, but the action needs a more recent confirmation."""


def confirmation_is_recent(confirmed_at: datetime | None, now: datetime) -> bool:
    return confirmed_at is not None and now - confirmed_at <= CONFIRMATION_LASTS


def confirmation_required() -> JSONResponse:
    """The page's fetch asks the person to confirm it is them, then sends the same request again."""
    detail = "Confirm it's you to continue."
    return JSONResponse({"detail": detail, "error": detail, "confirm_identity": True}, status_code=403)
