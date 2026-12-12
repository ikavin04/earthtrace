"""Append-only audit event contracts."""

from enum import Enum
from datetime import datetime, timezone
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from pydantic import JsonValue

from .common import utc_datetime


class AuditActorType(str, Enum):
    AGENT = "AGENT"
    SERVICE = "SERVICE"
    HUMAN = "HUMAN"
    SYSTEM = "SYSTEM"


class AuditEventType(str, Enum):
    INVESTIGATION_CREATED = "INVESTIGATION_CREATED"
    STATE_TRANSITION = "STATE_TRANSITION"
    AGENT_DECISION = "AGENT_DECISION"
    EVIDENCE_CREATED = "EVIDENCE_CREATED"
    EVIDENCE_VALIDATED = "EVIDENCE_VALIDATED"
    APPROVAL_CREATED = "APPROVAL_CREATED"
    APPROVAL_REJECTED = "APPROVAL_REJECTED"
    AUTHORIZATION_CONSUMED = "AUTHORIZATION_CONSUMED"
    ACTION_DISPATCHED = "ACTION_DISPATCHED"
    ACTION_DISPATCH_FAILED = "ACTION_DISPATCH_FAILED"
    ACTION_OUTCOME_UNKNOWN = "ACTION_OUTCOME_UNKNOWN"
    TOOL_SELECTED = "TOOL_SELECTED"
    TOOL_EXECUTED = "TOOL_EXECUTED"
    FAILURE_AND_RECOVERY = "FAILURE_AND_RECOVERY"
    AUDIT_OBJECTION = "AUDIT_OBJECTION"
    CORRECTION = "CORRECTION"
    HUMAN_APPROVAL = "HUMAN_APPROVAL"
    HUMAN_REJECTION = "HUMAN_REJECTION"
    HUMAN_REVIEW_DECISION = "HUMAN_REVIEW_DECISION"
    SECURITY_DECISION = "SECURITY_DECISION"
    FINAL_REPORT_GENERATED = "FINAL_REPORT_GENERATED"
    REPORT_GENERATED = "REPORT_GENERATED"


class AuditEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: UUID = Field(default_factory=uuid4)
    investigation_id: UUID
    actor: str = Field(min_length=1, max_length=200)
    actor_type: AuditActorType
    event_type: AuditEventType
    timestamp: utc_datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    action_id: UUID | None = None
    evidence_ids: tuple[UUID, ...] = Field(default_factory=tuple)
    details: dict[str, JsonValue] = Field(default_factory=dict)
    correlation_id: UUID | None = None
