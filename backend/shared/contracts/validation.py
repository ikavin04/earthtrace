"""Typed inputs and results for deterministic evidence and policy validation."""

from datetime import datetime, timezone
from enum import Enum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from .common import utc_datetime
from .approval import CanonicalAction
from .investigation import AreaOfInterest
from .workload import WorkloadProvenance


class ClaimType(str, Enum):
    OBSERVATION = "OBSERVATION"
    CALCULATION = "CALCULATION"
    DOCUMENT_FACT = "DOCUMENT_FACT"
    HYPOTHESIS = "HYPOTHESIS"
    MISSING_RECORD = "MISSING_RECORD"
    NO_APPROVAL_EXISTS = "NO_APPROVAL_EXISTS"
    FIRE_CAUSATION = "FIRE_CAUSATION"
    DEFORESTATION_CONFIRMATION = "DEFORESTATION_CONFIRMATION"
    LEGAL_CONCLUSION = "LEGAL_CONCLUSION"
    GENERAL = "GENERAL"


class ValidationStatus(str, Enum):
    PASSED = "PASSED"
    FAILED = "FAILED"


class ValidationSeverity(str, Enum):
    BLOCKER = "BLOCKER"
    WARNING = "WARNING"
    INFO = "INFO"


class MaterialClaim(BaseModel):
    """A typed claim; policy decisions use this category, not text inference."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    claim_id: UUID = Field(default_factory=uuid4)
    investigation_id: UUID
    statement: str = Field(min_length=1, max_length=10000)
    claim_type: ClaimType
    evidence_ids: tuple[UUID, ...] = Field(default_factory=tuple)
    workload_ids: tuple[UUID, ...] = Field(default_factory=tuple)
    material: bool = True
    processing_parameters: dict[str, JsonValue] = Field(default_factory=dict)
    metric_values: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def reject_duplicate_references(self) -> "MaterialClaim":
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("evidence_ids must not contain duplicates.")
        if len(set(self.workload_ids)) != len(self.workload_ids):
            raise ValueError("workload_ids must not contain duplicates.")
        return self


class ApprovalCheck(BaseModel):
    """A proposal for checking backend-recorded approval without authorizing dispatch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: CanonicalAction
    approval_id: UUID
    checked_at: utc_datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ValidationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    report_id: UUID = Field(default_factory=uuid4)
    investigation_id: UUID
    claims: tuple[MaterialClaim, ...] = Field(min_length=1)
    workloads: tuple[WorkloadProvenance, ...] = Field(default_factory=tuple)
    approval_checks: tuple[ApprovalCheck, ...] = Field(default_factory=tuple)
    area_of_interest: AreaOfInterest | None = None
    require_real_data: bool = False
    requested_at: utc_datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="after")
    def ensure_claim_scope_and_unique_ids(self) -> "ValidationRequest":
        if any(claim.investigation_id != self.investigation_id for claim in self.claims):
            raise ValueError("All claims must belong to the requested investigation.")
        if any(
            check.action.investigation_id != self.investigation_id
            for check in self.approval_checks
        ):
            raise ValueError("Approval checks must belong to the requested investigation.")
        claim_ids = [claim.claim_id for claim in self.claims]
        workload_ids = [item.workload.workload_id for item in self.workloads]
        if len(set(claim_ids)) != len(claim_ids):
            raise ValueError("claim IDs must be unique within a validation request.")
        if len(set(workload_ids)) != len(workload_ids):
            raise ValueError("workload IDs must be unique within a validation request.")
        return self


class ValidationFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str = Field(pattern=r"^[A-Z][A-Z0-9_.-]*$")
    severity: ValidationSeverity
    message: str = Field(min_length=1, max_length=2000)
    claim_id: UUID | None = None
    evidence_ids: tuple[UUID, ...] = Field(default_factory=tuple)
    details: dict[str, JsonValue] = Field(default_factory=dict)


class ValidationReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    report_id: UUID
    investigation_id: UUID
    status: ValidationStatus
    findings: tuple[ValidationFinding, ...] = Field(default_factory=tuple)
    validated_at: utc_datetime
    validation_evidence_id: UUID | None = None

    @model_validator(mode="after")
    def status_matches_findings(self) -> "ValidationReport":
        has_blocker = any(
            finding.severity == ValidationSeverity.BLOCKER for finding in self.findings
        )
        if (self.status == ValidationStatus.FAILED) != has_blocker:
            raise ValueError("Validation status must reflect whether blocker findings exist.")
        return self
