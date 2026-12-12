"""Append-only audit event contracts."""

from enum import Enum
from uuid import UUID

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
    AGENT_DECISION = "AGENT_DECISION"
    EVIDENCE_CREATED = "EVIDENCE_CREATED"
    TOOL_SELECTED = "TOOL_SELECTED"
    TOOL_EXECUTED = "TOOL_EXECUTED"
    FAILURE_AND_RECOVERY = "FAILURE_AND_RECOVERY"
    AUDIT_OBJECTION = "AUDIT_OBJECTION"
    CORRECTION = "CORRECTION"
    HUMAN_APPROVAL = "HUMAN_APPROVAL"
    HUMAN_REJECTION = "HUMAN_REJECTION"
    FINAL_REPORT_GENERATED = "FINAL_REPORT_GENERATED"


class AuditEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: UUID
    investigation_id: UUID
    actor: str = Field(min_length=1, max_length=200)
    actor_type: AuditActorType
    event_type: AuditEventType
    timestamp: utc_datetime
    action_id: UUID | None = None
    evidence_ids: tuple[UUID, ...] = Field(default_factory=tuple)
    details: dict[str, JsonValue] = Field(default_factory=dict)
