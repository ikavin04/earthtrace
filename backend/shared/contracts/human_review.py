"""Authenticated human-review decision contract."""

from datetime import datetime, timezone
from enum import Enum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from .common import utc_datetime


class HumanReviewOutcome(str, Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    NEEDS_MORE_EVIDENCE = "NEEDS_MORE_EVIDENCE"


class HumanReviewDecision(BaseModel):
    """A review decision proposal whose identity must be authenticated by a backend adapter."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    review_id: UUID = Field(default_factory=uuid4)
    evidence_id: UUID = Field(default_factory=uuid4)
    investigation_id: UUID
    reviewer_identity: str = Field(min_length=1, max_length=200)
    decision: HumanReviewOutcome
    related_evidence_ids: tuple[UUID, ...] = Field(default_factory=tuple)
    comments: str | None = Field(default=None, max_length=5000)
    timestamp: utc_datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
