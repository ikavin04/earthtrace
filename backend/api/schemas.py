"""Typed FastAPI request and response contracts."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from shared.contracts import (
    ApprovalContract,
    ApprovalDecision,
    AuditEvent,
    CanonicalAction,
    DataDesignation,
    EnvironmentalContextSignal,
    EvidenceRecord,
    HumanReviewOutcome,
    InvestigationMetadata,
    InvestigationStateSnapshot,
    InvestigationStatus,
    InvestigationWorkflowResult,
    MaterialClaim,
    utc_datetime,
)


class InvestigationRunAPIRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_date: utc_datetime
    end_date: utc_datetime
    maximum_cloud_cover_percent: float = Field(default=30.0, ge=0, le=100)
    minimum_temporal_separation_days: int = Field(default=180, gt=0)
    ndvi_change_threshold: float = Field(default=0.2, gt=0, le=2)
    minimum_valid_pixels: int = Field(default=4, ge=2)
    minimum_valid_pixel_fraction: float = Field(default=0.5, gt=0, le=1)
    require_cloud_mask: bool = True
    allow_reprojection: bool = False
    data_designation: DataDesignation = DataDesignation.SYNTHETIC
    context_signals: tuple[EnvironmentalContextSignal, ...] = ()
    proposed_claims: tuple[MaterialClaim, ...] = ()
    correction_max_iterations: int = Field(default=2, ge=0, le=5)
    require_human_approval_for_action: bool = False
    action_approval_id: UUID | None = None
    approved_action: CanonicalAction | None = None
    idempotency_key: str | None = Field(default=None, max_length=256)


class CancelInvestigationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)


class ApprovalSubmissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_type: str = Field(min_length=1, max_length=200)
    canonical_parameters: dict[str, object] = Field(default_factory=dict)
    action_id: UUID | None = None
    decision: ApprovalDecision
    reviewer_identity: str = Field(min_length=1, max_length=200)
    expires_at: utc_datetime


class HumanReviewSubmissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewer_identity: str = Field(min_length=1, max_length=200)
    decision: HumanReviewOutcome
    related_evidence_ids: tuple[UUID, ...] = ()
    comments: str | None = Field(default=None, max_length=5000)
    complete_investigation: bool = False
    validation_evidence_id: UUID | None = None


class HumanReviewSubmissionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    human_review_evidence: EvidenceRecord
    investigation_status: InvestigationStatus


class InvestigationProgressResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    investigation_id: UUID
    status: InvestigationStatus
    version: int
    checkpoint: dict[str, object] | None = None


class EvidenceListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    investigation_id: UUID
    count: int
    records: tuple[EvidenceRecord, ...]


class AuditListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    investigation_id: UUID
    count: int
    events: tuple[AuditEvent, ...]


class ReportResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    investigation_id: UUID
    report_evidence_id: UUID
    report: dict[str, object]


__all__ = [
    "ApprovalContract",
    "ApprovalSubmissionRequest",
    "AuditListResponse",
    "CancelInvestigationRequest",
    "EvidenceListResponse",
    "HumanReviewSubmissionRequest",
    "HumanReviewSubmissionResponse",
    "InvestigationMetadata",
    "InvestigationProgressResponse",
    "InvestigationRunAPIRequest",
    "InvestigationStateSnapshot",
    "InvestigationWorkflowResult",
    "ReportResponse",
]
