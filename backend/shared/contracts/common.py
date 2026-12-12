"""Common contract helpers."""

from datetime import datetime, timezone
from typing import Annotated

from pydantic import AfterValidator, BeforeValidator


def _require_timezone_aware(value: object) -> object:
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
    return value


def _normalize_utc(value: object) -> object:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    return value


utc_datetime = Annotated[
    datetime,
    BeforeValidator(_require_timezone_aware),
    AfterValidator(_normalize_utc),
]
