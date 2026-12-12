"""Typed investigation transition and state snapshot contracts."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from pydantic.types import StrictInt

from .common import utc_datetime
from .investigation import InvestigationMetadata, InvestigationStatus
from .audit import AuditActorType


class InvestigationTransitionRequest(BaseModel):
    """Validated request for a single optimistic state transition."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    investigation_id: UUID
    expected_state: InvestigationStatus
    expected_version: StrictInt = Field(ge=0)
    next_state: InvestigationStatus
    actor: str = Field(min_length=1, max_length=200)
    actor_type: AuditActorType
    reason: str = Field(min_length=1, max_length=2000)
    timestamp: utc_datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    validation_evidence_id: UUID | None = None
    human_review_evidence_id: UUID | None = None


class InvestigationTransitionRecord(BaseModel):
    """Immutable transition history entry."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    transition_id: UUID = Field(default_factory=uuid4)
    investigation_id: UUID
    actor: str = Field(min_length=1, max_length=200)
    actor_type: AuditActorType
    timestamp: utc_datetime
    previous_state: InvestigationStatus
    next_state: InvestigationStatus
    reason: str = Field(min_length=1, max_length=2000)
    version: int = Field(ge=1)
    validation_evidence_id: UUID | None = None
    human_review_evidence_id: UUID | None = None


class InvestigationStateSnapshot(BaseModel):
    """Read-only state and in-process transition history."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation: InvestigationMetadata
    version: int = Field(ge=0)
    transition_history: tuple[InvestigationTransitionRecord, ...]
