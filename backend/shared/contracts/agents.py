"""Common Pydantic agent boundary contracts."""

from enum import Enum
import re
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from .common import utc_datetime


class AgentResponsibility(str, Enum):
    INVESTIGATION_ORCHESTRATOR = "investigation_orchestrator"
    SATELLITE_INTELLIGENCE = "satellite_intelligence"
    CHANGE_DETECTION = "change_detection"
    ENVIRONMENTAL_ALTERNATIVE_EXPLANATION = "environmental_alternative_explanation"
    JURISDICTION_INTELLIGENCE = "jurisdiction_intelligence"
    ENVIRONMENTAL_RECORDS = "environmental_records"
    PUBLIC_RECORDS_PREPARATION = "public_records_preparation"
    SKEPTICAL_EVIDENCE_AUDITOR = "skeptical_evidence_auditor"
    INVESTIGATION_REPORT_AND_ACTION_PLANNER = "investigation_report_and_action_planner"


class AgentIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    role: AgentResponsibility
    responsibility: str = Field(min_length=10, max_length=1000)
    invocation_id: UUID


class AgentError(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    stable_code: str = Field(min_length=1, max_length=100, pattern=r"^[A-Z][A-Z0-9_.-]*$")
    message: str = Field(min_length=1, max_length=2000)
    retryable: bool
    component: str = Field(min_length=1, max_length=200)
    details: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("details")
    @classmethod
    def reject_secret_fields(cls, details: dict[str, JsonValue]) -> dict[str, JsonValue]:
        sensitive = re.compile(
            r"(?:secret|password|credential|api[_-]?key|access[_-]?token|authorization(?:[_-]header)?)$",
            re.IGNORECASE,
        )

        def check(value: object) -> None:
            if isinstance(value, dict):
                for key, nested in value.items():
                    if sensitive.search(key):
                        raise ValueError("agent error details must not contain secret-bearing fields")
                    check(nested)
            elif isinstance(value, list):
                for nested in value:
                    check(nested)

        check(details)
        return details


class ExecutionMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    started_at: utc_datetime
    completed_at: utc_datetime
    attempt_number: int = Field(ge=1, le=100)
    duration_seconds: float = Field(ge=0)

    @model_validator(mode="after")
    def validate_times(self) -> "ExecutionMetadata":
        if self.completed_at < self.started_at:
            raise ValueError("completed_at must not precede started_at")
        return self


class StructuredFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    finding: str = Field(min_length=1, max_length=5000)
    evidence_ids: tuple[UUID, ...] = Field(default_factory=tuple)
    uncertainty: str | None = Field(default=None, max_length=2000)
    limitations: tuple[str, ...] = Field(default_factory=tuple)
    structured_details: dict[str, JsonValue] = Field(default_factory=dict)


class AgentInputEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    agent: AgentIdentity
    evidence_ids: tuple[UUID, ...] = Field(default_factory=tuple)
    input_payload: dict[str, JsonValue]
    requested_at: utc_datetime


class AgentOutputEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    agent: AgentIdentity
    findings: tuple[StructuredFinding, ...] = Field(default_factory=tuple)
    evidence_ids: tuple[UUID, ...] = Field(default_factory=tuple)
    uncertainty: str | None = Field(default=None, max_length=3000)
    limitations: tuple[str, ...] = Field(default_factory=tuple)
    errors: tuple[AgentError, ...] = Field(default_factory=tuple)
    execution: ExecutionMetadata

    @model_validator(mode="after")
    def require_error_execution_consistency(self) -> "AgentOutputEnvelope":
        if self.errors and self.findings:
            raise ValueError("agent outputs with errors must not contain successful findings")
        return self
