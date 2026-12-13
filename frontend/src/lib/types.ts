/** Exact TypeScript contracts aligned with EarthTrace backend Pydantic schemas. */

export const ALL_INVESTIGATION_STATUSES = [
  "CREATED",
  "PLANNED",
  "AWAITING_APPROVAL",
  "EXECUTING",
  "VERIFYING",
  "AUDITING",
  "NEEDS_MORE_EVIDENCE",
  "AWAITING_HUMAN_REVIEW",
  "COMPLETED",
  "FAILED",
  "CANCELLED",
] as const;

export type InvestigationStatus = (typeof ALL_INVESTIGATION_STATUSES)[number];

export const ALL_EVIDENCE_TYPES = [
  "OBS",
  "CALC",
  "DOC",
  "HYP",
  "MISSING",
  "CONFLICT",
  "HUMAN",
  "TOOL",
] as const;

export type EvidenceType = (typeof ALL_EVIDENCE_TYPES)[number];

export type EvidenceVerificationStatus =
  | "UNVERIFIED"
  | "VERIFIED"
  | "CONTRADICTED"
  | "MISSING";

export type EvidenceRelationshipType =
  | "SUPPORTS"
  | "CONTRADICTS"
  | "DERIVED_FROM"
  | "SUPERSEDES"
  | "RELATED";

export type DataDesignation = "REAL" | "SYNTHETIC";
export type AuthoritativeProvenanceStatus =
  | "REAL"
  | "SYNTHETIC"
  | "CONFLICTING"
  | "UNKNOWN"
  | "UNAVAILABLE";

export interface AuthoritativeProvenanceSummary {
  status: AuthoritativeProvenanceStatus;
  reason: string;
  url_safety_verified?: boolean;
  provider_identity_verified?: boolean;
  metadata_consistency_verified?: boolean;
  asset_retrieval_verified?: boolean;
  sha256_integrity_verified?: boolean;
  cryptographic_signature_verified?: boolean;
  verified_source_urls: string[];
  acquisition_dates: string[];
  conflict_details: string[];
}

export type ApprovalDecision = "APPROVED" | "REJECTED";
export type HumanReviewOutcome = "APPROVED" | "REJECTED" | "NEEDS_MORE_EVIDENCE";

export type AuditActorType = "AGENT" | "SERVICE" | "HUMAN" | "SYSTEM";

export type SandcoverySpendingPolicy =
  | "FREE_ONLY"
  | "PAID_DISABLED"
  | "PAID_EXPLICITLY_AUTHORIZED";

export interface AreaOfInterest {
  geometry_type: "Point" | "Polygon" | "BoundingBox";
  coordinates: number[];
  interior_rings?: number[][];
  coordinate_reference_system: string;
}

export interface InvestigationScope {
  title: string;
  description: string;
  area_of_interest: AreaOfInterest;
  requested_start_date?: string | null;
  requested_end_date?: string | null;
}

export interface InvestigationMetadata {
  investigation_id: string;
  status: InvestigationStatus;
  scope: InvestigationScope;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface InvestigationTransitionRecord {
  transition_id: string;
  investigation_id: string;
  actor: string;
  actor_type: AuditActorType;
  timestamp: string;
  previous_state: InvestigationStatus;
  next_state: InvestigationStatus;
  reason: string;
  version: number;
  validation_evidence_id?: string | null;
  human_review_evidence_id?: string | null;
}

export interface InvestigationStateSnapshot {
  investigation: InvestigationMetadata;
  version: number;
  transition_history: InvestigationTransitionRecord[];
}

export interface InvestigationListItem {
  investigation: InvestigationMetadata;
  version: number;
  evidence_count: number;
  observation_count: number;
  change_count: number;
  conflict_count: number;
  latest_activity_at: string;
  potential_change_percent?: number | null;
  potential_change_area_m2?: number | null;
  data_designation?: DataDesignation | null;
  provenance?: AuthoritativeProvenanceSummary | null;
  review_status: string;
  has_report: boolean;
}

export interface InvestigationListResponse {
  count: number;
  items: InvestigationListItem[];
}

export interface EvidenceRelationship {
  related_evidence_id: string;
  relationship_type: EvidenceRelationshipType;
}

export interface SourceProvenance {
  source: string;
  source_url?: string | null;
  source_file_reference?: string | null;
  retrieval_timestamp: string;
  relevant_observation_date?: string | null;
}

export interface EvidenceRecord {
  evidence_id: string;
  investigation_id: string;
  evidence_type: EvidenceType;
  provenance: SourceProvenance;
  observation_or_exact_text: string;
  method_and_parameters: Record<string, unknown>;
  structured_result: Record<string, unknown>;
  verification_status: EvidenceVerificationStatus;
  related_evidence_ids: string[];
  relationships: EvidenceRelationship[];
}

export interface EvidenceListResponse {
  investigation_id: string;
  count: number;
  records: EvidenceRecord[];
  provenance?: AuthoritativeProvenanceSummary | null;
}

export interface AuditEvent {
  event_id: string;
  investigation_id: string;
  actor: string;
  actor_type: AuditActorType;
  event_type: string;
  timestamp: string;
  action_id?: string | null;
  evidence_ids: string[];
  details: Record<string, unknown>;
  correlation_id?: string | null;
}

export interface AuditListResponse {
  investigation_id: string;
  count: number;
  events: AuditEvent[];
}

export interface CanonicalAction {
  action_id: string;
  investigation_id: string;
  action_type: string;
  canonical_parameters: Record<string, unknown>;
  action_hash: string;
}

export interface ApprovalContract {
  approval_id: string;
  investigation_id: string;
  action_id: string;
  action_hash: string;
  decision: ApprovalDecision;
  reviewer_identity: string;
  timestamp: string;
  expires_at: string;
}

export interface ApprovalRecordWithExecution {
  approval: ApprovalContract;
  action_type: string;
  canonical_parameters: Record<string, unknown>;
  execution_status: string;
  execution_error_code?: string | null;
}

export interface ApprovalListResponse {
  investigation_id: string;
  count: number;
  records: ApprovalRecordWithExecution[];
  pending_actions: CanonicalAction[];
}

export interface HumanReviewSubmissionResponse {
  human_review_evidence: EvidenceRecord;
  investigation_status: InvestigationStatus;
}

export interface InvestigationProgressResponse {
  investigation_id: string;
  status: InvestigationStatus;
  version: number;
  checkpoint: {
    investigation_id?: string;
    run_id?: string;
    status?: string;
    cancelled?: boolean;
    cancellation_reason?: string | null;
    updated_at?: string;
    state?: {
      completed_nodes?: string[];
      failed_nodes?: string[];
      correction_iteration?: number;
      evidence_count?: number;
    };
  } | null;
}

export interface ReportClaimEntry {
  claim_id: string;
  statement: string;
  claim_type: string;
  evidence_ids: string[];
  evidence_types: EvidenceType[];
}

export interface ReportSections {
  executive_summary: string;
  investigation_location: string;
  investigation_scope: string;
  satellite_observations: string;
  acquisition_dates: string;
  geospatial_methodology: string;
  detected_changes: string;
  alternative_explanations: string;
  official_records_reviewed: string;
  jurisdictional_findings: string;
  missing_records: string;
  conflicting_evidence: string;
  skeptical_audit_findings: string;
  evidence_limitations: string;
  confidence_assessment: string;
  human_review_requirements: string;
  recommended_next_actions: string;
}

export interface InvestigationReportPayload {
  report_id: string;
  investigation_id: string;
  generated_at: string;
  cautious_conclusion: string;
  sections: ReportSections;
  material_claims: ReportClaimEntry[];
  evidence_by_type: Record<string, string[]>;
  unresolved_conflicts: string[];
  is_finalizable: boolean;
  blocking_reasons: string[];
  report_evidence_id?: string | null;
}

export interface ReportResponse {
  investigation_id: string;
  report_evidence_id: string;
  report: InvestigationReportPayload;
  provenance?: AuthoritativeProvenanceSummary | null;
}

export interface HealthStatusResponse {
  status: string;
  database_ok: boolean;
  schema_version: number;
  reviewer_authenticator_configured: boolean;
}

export interface SettingsStatusResponse {
  auth_mode: string;
  oidc_jwt_implemented: boolean;
  reviewer_authenticator_configured: boolean;
  sandcovery_default_policy: string;
  allow_paid_sandcovery: boolean;
  supported_satellite_indices: string[];
  unsupported_modalities: string[];
  jurisdiction_adapter_mode: string;
  official_records_adapter_mode: string;
  max_request_bytes: number;
  cors_origins: string[];
}

export interface AOIValidateResponse {
  valid: boolean;
  area_of_interest?: AreaOfInterest | null;
  geojson_geometry?: {
    type: string;
    coordinates: unknown;
  } | null;
  area_km2?: number | null;
  supports_satellite_raster_analysis: boolean;
  error_code?: string | null;
  message: string;
}

export interface WellknownCandidateRecord {
  agent_id: string;
  handle: string;
  name: string;
  kind: string;
  publisher_name?: string | null;
  declared_summary?: string | null;
  declared_protocols: string[];
  observed_status: string;
  observed_status_reason?: string | null;
  last_observed_ok_at?: string | null;
  last_probed_at?: string | null;
  claim_verified: boolean;
  primary_endpoint_url?: string | null;
  endpoint_validation: {
    raw_endpoint?: string | null;
    safe_for_human_review: boolean;
    reason: string;
  };
  prompt_injection_detected: boolean;
  injection_pattern_ids: string[];
  trust_note: string;
}

export interface WellknownResolutionRecommendation {
  requirement_name: string;
  need: string;
  require_live: boolean;
  recommended_agent_id?: string | null;
  recommended_handle?: string | null;
  recommended_endpoint?: string | null;
  confidence?: string | null;
  basis?: string | null;
  verified_status?: string | null;
  relaxed_constraints: string[];
  candidates: WellknownCandidateRecord[];
  human_review_required_before_use: boolean;
  auto_executed: false;
  evidence_ids: string[];
}

export interface WellknownDiscoveryResult {
  investigation_id: string;
  discovered_at: string;
  recommendations: WellknownResolutionRecommendation[];
  evidence_ids: string[];
  missing_evidence_ids: string[];
}

export interface SandcoveryExecutionLogResponse {
  default_spending_policy: string;
  allow_paid_sandcovery: boolean;
  live_verification_status: string;
  legacy_log_disclaimer: string;
  count: number;
  entries: Array<{
    timestamp: string;
    sandbox_id?: string | null;
    provider?: string | null;
    exit_code?: number | null;
    execution_status: string;
    cleanup_status: string;
    duration_seconds?: number | null;
  }>;
}
