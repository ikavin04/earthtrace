"""Typed FastAPI request and response contracts."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from services.provenance import AuthoritativeProvenanceStatus, AuthoritativeProvenanceSummary
from shared.contracts import (
    ApprovalContract,
    ApprovalDecision,
    AreaOfInterest,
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
    RemoteExecutionManifest,
    SandcoverySpendingPolicy,
    SandcoveryWorkloadExecutionReport,
    WellknownDiscoveryResult,
    WellknownRequirementQuery,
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
    data_designation: DataDesignation | None = None
    context_signals: tuple[EnvironmentalContextSignal, ...] = ()
    proposed_claims: tuple[MaterialClaim, ...] = ()
    correction_max_iterations: int = Field(default=2, ge=0, le=5)
    require_human_approval_for_action: bool = False
    action_approval_id: UUID | None = None
    approved_action: CanonicalAction | None = None
    idempotency_key: str | None = Field(default=None, max_length=256)
    discover_external_capabilities: bool = False
    capability_needs: tuple[WellknownRequirementQuery, ...] = ()


class WellknownDiscoverAPIRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    queries: tuple[WellknownRequirementQuery, ...] = ()
    verify_top_status: bool = True


class SandcoveryExecuteAPIRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manifest: RemoteExecutionManifest
    slug: str = Field(default="ec2/2x4", min_length=3, max_length=100)
    selected_slug: str | None = Field(default=None, min_length=3, max_length=100)
    ttl_seconds: int = Field(default=180, ge=60, le=300)
    max_permitted_ttl_seconds: int = Field(default=300, ge=60, le=300)
    execution_timeout_seconds: int = Field(default=120, ge=10, le=240)
    max_transfer_bytes: int = Field(default=1024 * 1024, gt=0, le=10 * 1024 * 1024)
    spending_policy: SandcoverySpendingPolicy = SandcoverySpendingPolicy.FREE_ONLY
    max_estimated_micro_usd: int | None = Field(default=None, ge=0, le=1_000_000)
    approval_id: UUID | None = None
    action_id: UUID | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=255)


class CancelInvestigationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)

    @field_validator("actor", "reason")
    @classmethod
    def require_non_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("must not be empty or whitespace")
        return cleaned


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
    provenance: AuthoritativeProvenanceSummary | None = None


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
    provenance: AuthoritativeProvenanceSummary | None = None


class HealthStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    database_ok: bool
    schema_version: int
    reviewer_authenticator_configured: bool


class SettingsStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auth_mode: str
    oidc_jwt_implemented: bool
    reviewer_authenticator_configured: bool
    sandcovery_default_policy: str
    allow_paid_sandcovery: bool
    supported_satellite_indices: tuple[str, ...]
    unsupported_modalities: tuple[str, ...]
    jurisdiction_adapter_mode: str
    official_records_adapter_mode: str
    max_request_bytes: int
    cors_origins: tuple[str, ...]


class AOIValidateAPIRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    area_of_interest: AreaOfInterest | None = None
    geojson: dict[str, Any] | None = None
    crs: str = Field(default="EPSG:4326", min_length=1, max_length=128)
    maximum_area_km2: float = Field(default=25.0, gt=0, le=500.0)


class AOIValidateAPIResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: bool
    area_of_interest: AreaOfInterest | None = None
    geojson_geometry: dict[str, Any] | None = None
    area_km2: float | None = None
    supports_satellite_raster_analysis: bool = False
    error_code: str | None = None
    message: str


class InvestigationListItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    investigation: InvestigationMetadata
    version: int
    evidence_count: int
    observation_count: int
    change_count: int
    conflict_count: int
    latest_activity_at: utc_datetime
    potential_change_percent: float | None = None
    potential_change_area_m2: float | None = None
    data_designation: DataDesignation | None = None
    provenance: AuthoritativeProvenanceSummary | None = None
    review_status: str
    has_report: bool


class InvestigationListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int
    items: tuple[InvestigationListItem, ...]


class ApprovalRecordWithExecution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval: ApprovalContract
    action_type: str
    canonical_parameters: dict[str, object]
    execution_status: str
    execution_error_code: str | None = None


class ApprovalListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    investigation_id: UUID
    count: int
    records: tuple[ApprovalRecordWithExecution, ...]
    pending_actions: tuple[CanonicalAction, ...] = ()


class SandcoveryExecutionLogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timestamp: str
    sandbox_id: str | None = None
    provider: str | None = None
    exit_code: int | None = None
    execution_status: str
    cleanup_status: str
    duration_seconds: float | None = None


class SandcoveryExecutionLogResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_spending_policy: str
    allow_paid_sandcovery: bool
    live_verification_status: str
    legacy_log_disclaimer: str
    count: int
    entries: tuple[SandcoveryExecutionLogEntry, ...]


__all__ = [
    "AOIValidateAPIRequest",
    "AOIValidateAPIResponse",
    "ApprovalContract",
    "ApprovalListResponse",
    "ApprovalRecordWithExecution",
    "ApprovalSubmissionRequest",
    "AuditListResponse",
    "AuthoritativeProvenanceStatus",
    "AuthoritativeProvenanceSummary",
    "CancelInvestigationRequest",
    "EvidenceListResponse",
    "HealthStatusResponse",
    "HumanReviewSubmissionRequest",
    "HumanReviewSubmissionResponse",
    "InvestigationListItem",
    "InvestigationListResponse",
    "InvestigationMetadata",
    "InvestigationProgressResponse",
    "InvestigationRunAPIRequest",
    "InvestigationStateSnapshot",
    "InvestigationWorkflowResult",
    "ReportResponse",
    "SandcoveryExecuteAPIRequest",
    "SandcoveryExecutionLogEntry",
    "SandcoveryExecutionLogResponse",
    "SandcoveryWorkloadExecutionReport",
    "SettingsStatusResponse",
    "WellknownDiscoverAPIRequest",
    "WellknownDiscoveryResult",
]
