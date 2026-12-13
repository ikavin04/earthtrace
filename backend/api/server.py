"""ASGI server entrypoint for EarthTrace FastAPI backend.

Starts with a file-backed SQLite foundation and explicit non-production local-dev
authenticator configuration (production OIDC/JWT remains unimplemented; reviewer
endpoints fail closed when EARTHTRACE_LOCAL_DEV_REVIEWERS is unset).
"""

from __future__ import annotations

import os
from pathlib import Path

from services.foundation import EarthTraceFoundation
from services.persistence import DEFAULT_DATABASE_PATH

from .app import create_app


def _build_local_dev_reviewer_authenticator():
    raw = os.getenv("EARTHTRACE_LOCAL_DEV_REVIEWERS", "").strip()
    if not raw:
        return None
    allowed = frozenset(item.strip() for item in raw.split(",") if item.strip())
    if not allowed:
        return None
    return lambda identity: identity in allowed


def create_default_app():
    db_path = Path(os.getenv("EARTHTRACE_DB_PATH", str(DEFAULT_DATABASE_PATH)))
    allow_paid = os.getenv("EARTHTRACE_ALLOW_PAID_SANDCOVERY", "0").strip() == "1"
    foundation = EarthTraceFoundation(
        db_path,
        reviewer_authenticator=_build_local_dev_reviewer_authenticator(),
        allow_paid_sandcovery=allow_paid,
    )
    return create_app(foundation)


app = create_default_app()
