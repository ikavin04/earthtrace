"""Typed Pydantic v2 contracts for the nine specialist responsibilities and workflow."""

from datetime import datetime
from enum import Enum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from .agents import AgentError, AgentOutputEnvelope, AgentResponsibility
from .approval import CanonicalAction
from .common import utc_datetime
from .evidence import EvidenceRecord, EvidenceType
from .investigation import AreaOfInterest, InvestigationMetadata, InvestigationStatus
from .phase5 import WellknownDiscoveryResult, WellknownRequirementQuery
from .satellite import (
    SatelliteAnalysisResult,
    SatelliteObservationPair,
    SatelliteSearchRequest,
    SensorModality,
)
from .validation import ClaimType, MaterialClaim, ValidationReport
from .workload import DataDesignation, WorkloadProvenance


class RetrievedAssetSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    observation_id: UUID
    product_id: str
    band: str
    sensor_type: SensorModality = SensorModality.OPTICAL
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    byte_size: int = Field(gt=0)
    crs: str
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    transform: tuple[float, ...]
    nodata: float | int | None = None
    scales: tuple[float, ...]
    offsets: tuple[float, ...]
    retrieved_at: utc_datetime


class SatelliteIntelligenceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    search_request: SatelliteSearchRequest
    run_id: UUID = Field(default_factory=uuid4)
    data_designation: DataDesignation = DataDesignation.REAL


class SatelliteIntelligenceOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    selected_pair: SatelliteObservationPair | None = None
    retrieved_assets: tuple[RetrievedAssetSummary, ...] = ()
    sensor_modalities: tuple[SensorModality, ...] = ()
    observation_evidence_ids: tuple[UUID, ...] = ()
    missing_evidence_ids: tuple[UUID, ...] = ()
    available_without_retrieval: bool = False
    envelope: AgentOutputEnvelope


class ChangeDetectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    search_request: SatelliteSearchRequest
    pair: SatelliteObservationPair
    retrieved_assets: tuple[RetrievedAssetSummary, ...]
    observation_evidence_ids: tuple[UUID, ...]
    output_path: str = Field(min_length=1, max_length=1000)
    run_id: UUID
    data_designation: DataDesignation


class ChangeDetectionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    analysis: SatelliteAnalysisResult | None = None
    workload_provenance: WorkloadProvenance | None = None
    calculation_evidence_id: UUID | None = None
    envelope: AgentOutputEnvelope


class AlternativeCategory(str, Enum):
    FIRE = "FIRE"
    SEASONAL_VARIATION = "SEASONAL_VARIATION"
    AGRICULTURE = "AGRICULTURE"
    PLANTATION_HARVESTING = "PLANTATION_HARVESTING"
    URBAN_DEVELOPMENT = "URBAN_DEVELOPMENT"
    FLOODING = "FLOODING"
    TEMPORARY_VEGETATION_LOSS = "TEMPORARY_VEGETATION_LOSS"
    NATURAL_DISTURBANCE = "NATURAL_DISTURBANCE"
    OTHER = "OTHER"


class HypothesisPlausibility(str, Enum):
    HIGH = "HIGH"
    MODERATE = "MODERATE"
    LOW = "LOW"
    UNCERTAIN = "UNCERTAIN"


class EnvironmentalContextSignal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    signal_type: AlternativeCategory
    source: str = Field(min_length=1, max_length=300)
    source_url: str | None = Field(default=None, max_length=500)
    observed_at: utc_datetime | None = None
    distance_km: float | None = Field(default=None, ge=0.0)
    summary: str = Field(min_length=1, max_length=2000)
    evidence_id: UUID | None = None


class AlternativeHypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    hypothesis_id: UUID = Field(default_factory=uuid4)
    category: AlternativeCategory
    title: str = Field(min_length=1, max_length=300)
    explanation: str = Field(min_length=1, max_length=4000)
    plausibility: HypothesisPlausibility
    plausibility_rationale: str = Field(min_length=1, max_length=2000)
    weakness_rationale: str = Field(min_length=1, max_length=2000)
    temporal_relationship: str = Field(min_length=1, max_length=1000)
    supporting_evidence_ids: tuple[UUID, ...] = ()
    contradicting_evidence_ids: tuple[UUID, ...] = ()
    missing_observations: tuple[str, ...] = ()
    evidence_id: UUID


class AlternativeExplanationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    area_of_interest: AreaOfInterest
    calculation_evidence_id: UUID | None = None
    analysis: SatelliteAnalysisResult | None = None
    observation_evidence_ids: tuple[UUID, ...] = ()
    context_signals: tuple[EnvironmentalContextSignal, ...] = ()


class AlternativeExplanationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    hypotheses: tuple[AlternativeHypothesis, ...] = ()
    hypothesis_evidence_ids: tuple[UUID, ...] = ()
    missing_evidence_ids: tuple[UUID, ...] = ()
    envelope: AgentOutputEnvelope


class JurisdictionVerificationBasis(str, Enum):
    VERIFIED_OFFICIAL_SOURCE = "VERIFIED_OFFICIAL_SOURCE"
    INFERRED = "INFERRED"
    UNCERTAIN = "UNCERTAIN"


class AuthorityCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=300)
    role_description: str = Field(min_length=1, max_length=1000)
    country: str = Field(min_length=1, max_length=200)
    administrative_area: str = Field(min_length=1, max_length=300)
    official_url: str | None = Field(default=None, max_length=500)
    public_record_system: str | None = Field(default=None, max_length=500)
    publicly_accessible: bool | None = None
    access_date: utc_datetime
    verified: bool


class JurisdictionProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    country: str = Field(min_length=1, max_length=200)
    administrative_area: str = Field(min_length=1, max_length=300)
    authorities: tuple[AuthorityCandidate, ...] = ()
    environmental_agencies: tuple[str, ...] = ()
    public_record_systems: tuple[str, ...] = ()
    source_urls: tuple[str, ...] = ()
    access_dates: tuple[utc_datetime, ...] = ()
    verification_basis: JurisdictionVerificationBasis
    uncertainty_notes: tuple[str, ...] = ()


class JurisdictionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    area_of_interest: AreaOfInterest
    requested_at: utc_datetime


class JurisdictionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    profile: JurisdictionProfile
    evidence_ids: tuple[UUID, ...] = ()
    missing_evidence_ids: tuple[UUID, ...] = ()
    envelope: AgentOutputEnvelope


class BoundaryRelation(str, Enum):
    INSIDE_DOCUMENTED_BOUNDARY = "INSIDE_DOCUMENTED_BOUNDARY"
    PARTIALLY_OUTSIDE_DOCUMENTED_BOUNDARY = "PARTIALLY_OUTSIDE_DOCUMENTED_BOUNDARY"
    OUTSIDE_DOCUMENTED_BOUNDARY = "OUTSIDE_DOCUMENTED_BOUNDARY"
    NO_BOUNDARY_DOCUMENTED = "NO_BOUNDARY_DOCUMENTED"
    BOUNDARY_UNVERIFIED = "BOUNDARY_UNVERIFIED"


class OfficialDocumentRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: str = Field(min_length=1, max_length=300)
    title: str = Field(min_length=1, max_length=500)
    authority: str = Field(min_length=1, max_length=300)
    source_url: str = Field(min_length=1, max_length=500)
    publication_date: utc_datetime | None = None
    retrieval_date: utc_datetime
    page_numbers: tuple[int, ...] = ()
    exact_quotations: tuple[str, ...] = ()
    project_boundary: AreaOfInterest | None = None
    boundary_comparison: BoundaryRelation
    document_claims: tuple[str, ...] = ()
    untrusted_scan_injection_detected: bool = False
    evidence_id: UUID


class EnvironmentalRecordsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    area_of_interest: AreaOfInterest
    jurisdiction: JurisdictionProfile
    start_date: utc_datetime
    end_date: utc_datetime


class EnvironmentalRecordsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    documents: tuple[OfficialDocumentRecord, ...] = ()
    document_evidence_ids: tuple[UUID, ...] = ()
    missing_evidence_ids: tuple[UUID, ...] = ()
    conflict_evidence_ids: tuple[UUID, ...] = ()
    envelope: AgentOutputEnvelope


class PublicRecordsRequestDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    draft_id: UUID = Field(default_factory=uuid4)
    target_authority: str = Field(min_length=1, max_length=300)
    country: str = Field(min_length=1, max_length=200)
    administrative_area: str = Field(min_length=1, max_length=300)
    requested_documents: tuple[str, ...] = Field(min_length=1)
    justification: str = Field(min_length=1, max_length=4000)
    missing_evidence_ids: tuple[UUID, ...] = Field(min_length=1)
    procedure_source_urls: tuple[str, ...] = ()
    unverified_procedure_notes: tuple[str, ...] = ()
    draft_text: str = Field(min_length=1, max_length=10000)
    requires_human_approval: bool = True
    submitted: bool = False
    proposed_action: CanonicalAction
    evidence_id: UUID

    @model_validator(mode="after")
    def enforce_draft_only(self) -> "PublicRecordsRequestDraft":
        if not self.requires_human_approval:
            raise ValueError("public records drafts must always require human approval")
        if self.submitted:
            raise ValueError("public records preparation agent cannot mark drafts as submitted")
        return self


class PublicRecordsPrepInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    jurisdiction: JurisdictionProfile
    missing_evidence_ids: tuple[UUID, ...] = ()
    missing_descriptions: tuple[str, ...] = ()


class PublicRecordsPrepOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    drafts: tuple[PublicRecordsRequestDraft, ...] = ()
    evidence_ids: tuple[UUID, ...] = ()
    envelope: AgentOutputEnvelope


class AuditObjectionSeverity(str, Enum):
    BLOCKER = "BLOCKER"
    WARNING = "WARNING"


class ObjectionResolutionStatus(str, Enum):
    OPEN = "OPEN"
    ACCEPTED = "ACCEPTED"
    REJECTED_WITH_EVIDENCE = "REJECTED_WITH_EVIDENCE"
    NEEDS_ADDITIONAL_EVIDENCE = "NEEDS_ADDITIONAL_EVIDENCE"
    ESCALATED_TO_HUMAN_REVIEW = "ESCALATED_TO_HUMAN_REVIEW"


class AuditObjection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    objection_id: UUID = Field(default_factory=uuid4)
    claim_being_challenged: str = Field(min_length=1, max_length=4000)
    challenged_claim_id: UUID | None = None
    relevant_evidence_ids: tuple[UUID, ...] = ()
    reason: str = Field(min_length=1, max_length=4000)
    severity: AuditObjectionSeverity
    additional_evidence_required: str = Field(min_length=1, max_length=2000)
    recommended_correction: str = Field(min_length=1, max_length=2000)
    target_role: AgentResponsibility
    resolution_status: ObjectionResolutionStatus


class SkepticalAuditInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    original_evidence_records: tuple[EvidenceRecord, ...] = Field(min_length=1)
    claims: tuple[MaterialClaim, ...] = ()
    satellite_analysis: SatelliteAnalysisResult | None = None
    processing_parameters: dict[str, JsonValue] = Field(default_factory=dict)
    known_limitations: tuple[str, ...] = ()
    prior_objections: tuple[AuditObjection, ...] = ()
    correction_iteration: int = Field(default=0, ge=0, le=10)


class SkepticalAuditOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    objections: tuple[AuditObjection, ...] = ()
    audit_outcome: ObjectionResolutionStatus
    blocks_final_report: bool
    routed_correction_roles: tuple[AgentResponsibility, ...] = ()
    evidence_ids: tuple[UUID, ...] = ()
    envelope: AgentOutputEnvelope


class CautiousConclusionCategory(str, Enum):
    CONSISTENT_WITH_DOCUMENTED_APPROVAL = "Consistent with documented approval"
    CHANGE_OUTSIDE_DOCUMENTED_BOUNDARY_REFER_FOR_REVIEW = (
        "Change outside documented boundary — refer for review"
    )
    NOT_EXPLAINED_BY_AVAILABLE_RECORDS = "Not explained by available records"
    DETECTION_UNRELIABLE = "Detection unreliable"
    INSUFFICIENT_EVIDENCE = "Insufficient evidence"
    REQUIRES_FIELD_INVESTIGATION = "Requires field investigation"


class ReportClaimEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    claim_id: UUID
    statement: str = Field(min_length=1, max_length=5000)
    claim_type: ClaimType
    evidence_ids: tuple[UUID, ...] = Field(min_length=1)
    evidence_types: tuple[EvidenceType, ...] = Field(min_length=1)


class ReportSections(BaseModel):
    """All 17 required sections of an EarthTrace investigation report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    executive_summary: str = Field(min_length=1)
    investigation_location: str = Field(min_length=1)
    investigation_scope: str = Field(min_length=1)
    satellite_observations: str = Field(min_length=1)
    acquisition_dates: str = Field(min_length=1)
    geospatial_methodology: str = Field(min_length=1)
    detected_changes: str = Field(min_length=1)
    alternative_explanations: str = Field(min_length=1)
    official_records_reviewed: str = Field(min_length=1)
    jurisdictional_findings: str = Field(min_length=1)
    missing_records: str = Field(min_length=1)
    conflicting_evidence: str = Field(min_length=1)
    skeptical_audit_findings: str = Field(min_length=1)
    evidence_limitations: str = Field(min_length=1)
    confidence_assessment: str = Field(min_length=1)
    human_review_requirements: str = Field(min_length=1)
    recommended_next_actions: str = Field(min_length=1)


class InvestigationReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    report_id: UUID = Field(default_factory=uuid4)
    investigation_id: UUID
    generated_at: utc_datetime
    cautious_conclusion: CautiousConclusionCategory
    sections: ReportSections
    material_claims: tuple[ReportClaimEntry, ...] = ()
    evidence_by_type: dict[str, tuple[UUID, ...]] = Field(default_factory=dict)
    unresolved_conflicts: tuple[UUID, ...] = ()
    is_finalizable: bool
    blocking_reasons: tuple[str, ...] = ()
    report_evidence_id: UUID | None = None


class ReportBuildInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation: InvestigationMetadata
    original_evidence_records: tuple[EvidenceRecord, ...]
    satellite_analysis: SatelliteAnalysisResult | None = None
    alternatives: AlternativeExplanationOutput | None = None
    jurisdiction: JurisdictionProfile | None = None
    records: EnvironmentalRecordsOutput | None = None
    public_record_drafts: PublicRecordsPrepOutput | None = None
    audit_output: SkepticalAuditOutput | None = None
    validation_report: ValidationReport | None = None
    human_review_evidence_ids: tuple[UUID, ...] = ()


class ReportBuildOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    report: InvestigationReport
    envelope: AgentOutputEnvelope


class InvestigationPlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    step_name: str
    role: AgentResponsibility
    depends_on: tuple[str, ...] = ()
    parallel_group: str | None = None


class InvestigationWorkflowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    satellite_request: SatelliteSearchRequest
    context_signals: tuple[EnvironmentalContextSignal, ...] = ()
    proposed_claims: tuple[MaterialClaim, ...] = ()
    correction_max_iterations: int = Field(default=2, ge=0, le=5)
    data_designation: DataDesignation = DataDesignation.SYNTHETIC
    require_human_approval_for_action: bool = False
    action_approval_id: UUID | None = None
    approved_action: CanonicalAction | None = None
    idempotency_key: str | None = Field(default=None, max_length=256)
    discover_external_capabilities: bool = False
    capability_needs: tuple[WellknownRequirementQuery, ...] = ()


class InvestigationWorkflowResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: UUID
    investigation_id: UUID
    final_state: InvestigationStatus
    plan: tuple[InvestigationPlanStep, ...] = ()
    completed_nodes: tuple[str, ...] = ()
    failed_nodes: tuple[str, ...] = ()
    partial_success: bool = False
    cancelled: bool = False
    correction_iterations: int = 0
    evidence_ids: tuple[UUID, ...] = ()
    agent_outputs: dict[str, AgentOutputEnvelope] = Field(default_factory=dict)
    satellite_analysis: SatelliteAnalysisResult | None = None
    hypotheses: tuple[AlternativeHypothesis, ...] = ()
    jurisdiction: JurisdictionProfile | None = None
    documents: tuple[OfficialDocumentRecord, ...] = ()
    public_record_drafts: tuple[PublicRecordsRequestDraft, ...] = ()
    objections: tuple[AuditObjection, ...] = ()
    validation_report: ValidationReport | None = None
    report: InvestigationReport | None = None
    wellknown_discovery: WellknownDiscoveryResult | None = None
    errors: tuple[AgentError, ...] = ()
