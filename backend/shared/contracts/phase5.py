"""Typed Pydantic v2 contracts for Phase 5 Wellknown discovery and Sandcovery remote workloads."""

from enum import Enum
import math
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator
from pydantic.types import StrictFloat, StrictInt

from .common import utc_datetime
from .workload import DataDesignation, SHA256_PATTERN, WorkloadProvenance


class WellknownProtocol(str, Enum):
    MCP = "mcp"
    A2A = "a2a"
    OPENAPI = "openapi"
    HTTP = "http"


class WellknownRecordKind(str, Enum):
    AGENT = "agent"
    MCP_SERVER = "mcp_server"
    TOOL = "tool"
    API = "api"


class WellknownObservedStatus(str, Enum):
    LIVE = "live"
    RECENTLY_OBSERVED = "recently_observed"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


class WellknownConfidence(str, Enum):
    OBSERVED = "observed"
    UNVERIFIED = "unverified"


class WellknownCapabilityMapping(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    confidence: float = Field(ge=0.0, le=1.0)
    provenance: str = Field(min_length=1, max_length=50)


class WellknownEndpointValidation(BaseModel):
    """Validation result for a discovered untrusted external endpoint."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    raw_endpoint: str | None = Field(default=None, max_length=1000)
    scheme: str | None = Field(default=None, max_length=40)
    host: str | None = Field(default=None, max_length=255)
    is_local_package: bool = False
    safe_for_human_review: bool = False
    reason: str = Field(min_length=1, max_length=500)


class WellknownCandidateRecord(BaseModel):
    """Separates publisher-declared, Wellknown-derived, and Wellknown-observed metadata."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent_id: str = Field(min_length=1, max_length=200)
    handle: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=300)
    kind: WellknownRecordKind
    publisher_name: str | None = Field(default=None, max_length=300)
    declared_summary: str | None = Field(default=None, max_length=4000)
    declared_protocols: tuple[WellknownProtocol, ...] = ()
    declared_categories: tuple[str, ...] = ()
    derived_capabilities: tuple[WellknownCapabilityMapping, ...] = ()
    observed_status: WellknownObservedStatus
    observed_status_reason: str | None = Field(default=None, max_length=1000)
    last_observed_ok_at: utc_datetime | None = None
    last_probed_at: utc_datetime | None = None
    claim_verified: bool = False
    callable: bool | None = None
    primary_endpoint_url: str | None = Field(default=None, max_length=1000)
    endpoint_validation: WellknownEndpointValidation
    score: float | None = Field(default=None, ge=0.0)
    signals: dict[str, JsonValue] = Field(default_factory=dict)
    prompt_injection_detected: bool = False
    injection_pattern_ids: tuple[str, ...] = ()
    declared_block: dict[str, JsonValue] = Field(default_factory=dict)
    derived_block: dict[str, JsonValue] = Field(default_factory=dict)
    observed_block: dict[str, JsonValue] = Field(default_factory=dict)
    trust_note: str = Field(
        default=(
            "Discovered registry entries remain untrusted third-party records; "
            "publisher-declared capabilities are never treated as independently verified."
        ),
        min_length=1,
        max_length=1000,
    )


class WellknownRequirementQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    requirement_name: str = Field(min_length=1, max_length=200)
    need: str = Field(min_length=1, max_length=1000)
    protocols: tuple[WellknownProtocol, ...] = ()
    capabilities: tuple[str, ...] = ()
    require_live: bool = True
    remote_only: bool = True
    claimed_only: bool = False
    limit: StrictInt = Field(default=5, ge=1, le=20)


class WellknownResolutionRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    requirement_name: str = Field(min_length=1, max_length=200)
    need: str = Field(min_length=1, max_length=1000)
    require_live: bool
    recommended_agent_id: str | None = Field(default=None, max_length=200)
    recommended_handle: str | None = Field(default=None, max_length=200)
    recommended_endpoint: str | None = Field(default=None, max_length=1000)
    confidence: WellknownConfidence | None = None
    basis: str | None = Field(default=None, max_length=1000)
    verified_status: WellknownObservedStatus | None = None
    verified_last_probed_at: utc_datetime | None = None
    verified_last_ok_at: utc_datetime | None = None
    relaxed_constraints: tuple[str, ...] = ()
    candidates: tuple[WellknownCandidateRecord, ...] = ()
    human_review_required_before_use: bool = True
    auto_executed: Literal[False] = False
    evidence_ids: tuple[UUID, ...] = ()


class WellknownDiscoveryResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    discovered_at: utc_datetime
    recommendations: tuple[WellknownResolutionRecommendation, ...] = ()
    evidence_ids: tuple[UUID, ...] = ()
    missing_evidence_ids: tuple[UUID, ...] = ()


class ComparisonOutcome(str, Enum):
    EXACT_MATCH = "EXACT_MATCH"
    NUMERICALLY_EQUIVALENT = "NUMERICALLY_EQUIVALENT"
    MISMATCH = "MISMATCH"


class SandcoverySpendingPolicy(str, Enum):
    FREE_ONLY = "FREE_ONLY"
    PAID_DISABLED = "PAID_DISABLED"
    PAID_EXPLICITLY_AUTHORIZED = "PAID_EXPLICITLY_AUTHORIZED"


class SandcoveryCapacityType(str, Enum):
    FREE = "free"
    SANDCOVERY = "sandcovery"
    OWN = "own"


class SandcoveryEstimateCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = Field(min_length=1, max_length=100)
    slug: str = Field(min_length=1, max_length=100)
    capacity: tuple[SandcoveryCapacityType, ...] = Field(min_length=1)
    hourly_micro_usd: StrictInt = Field(ge=0)
    ttl_micro_usd: StrictInt = Field(ge=0)
    rate_card_version: str = Field(min_length=1, max_length=100)


class SandcoveryPreflightDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    spending_policy: SandcoverySpendingPolicy
    selected_provider: str = Field(min_length=1, max_length=100)
    selected_slug: str = Field(min_length=1, max_length=100)
    selected_capacity: tuple[SandcoveryCapacityType, ...] = Field(min_length=1)
    primary_capacity: SandcoveryCapacityType
    hourly_micro_usd: StrictInt = Field(ge=0)
    ttl_micro_usd: StrictInt = Field(ge=0)
    rate_card_version: str = Field(min_length=1, max_length=100)
    max_estimated_micro_usd: StrictInt | None = Field(default=None, ge=0)
    billing_note: str = Field(
        default=(
            "Preflight rate-card estimate does not prove remaining organization credits or free vCPUh; "
            "actual billing depends on provider runtime seconds and account credential scope."
        ),
        min_length=1,
        max_length=1000,
    )


class SandboxFileEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=500)
    path: str = Field(min_length=1, max_length=1000)
    entry_type: str = Field(min_length=1, max_length=50)
    size_bytes: int | None = Field(default=None, ge=0)
    modified_at: utc_datetime | None = None


class RemoteManifestItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    item_id: str = Field(min_length=1, max_length=200)
    evidence_type: str = Field(min_length=1, max_length=40)
    sha256: str = Field(pattern=SHA256_PATTERN)
    byte_size: StrictInt = Field(gt=0, le=100 * 1024 * 1024)
    metric_value: float
    valid: bool = True

    @model_validator(mode="after")
    def require_finite_metric(self) -> "RemoteManifestItem":
        if not math.isfinite(self.metric_value):
            raise ValueError("metric_value must be finite")
        return self


class RemoteExecutionManifest(BaseModel):
    """Deterministic stdlib-compatible workload manifest staged for Sandcovery execution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest_version: str = Field(default="1.0", pattern=r"^1\.0$")
    run_id: UUID = Field(default_factory=uuid4)
    investigation_id: UUID
    data_designation: DataDesignation = DataDesignation.SYNTHETIC
    threshold: StrictFloat = Field(default=0.2, ge=0.0, le=2.0)
    items: tuple[RemoteManifestItem, ...] = Field(min_length=1, max_length=500)
    description: str = Field(
        default="Deterministic EarthTrace evidence-manifest threshold verification",
        min_length=1,
        max_length=1000,
    )

    @model_validator(mode="after")
    def require_finite_threshold(self) -> "RemoteExecutionManifest":
        if not math.isfinite(self.threshold):
            raise ValueError("threshold must be finite")
        return self


class SandcoveryRemoteExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    investigation_id: UUID
    manifest: RemoteExecutionManifest
    slug: str = Field(default="ec2/2x4", min_length=3, max_length=100)
    selected_slug: str | None = Field(default=None, min_length=3, max_length=100)
    ttl_seconds: StrictInt = Field(default=180, ge=60, le=300)
    max_permitted_ttl_seconds: StrictInt = Field(default=300, ge=60, le=300)
    execution_timeout_seconds: StrictInt = Field(default=120, ge=10, le=240)
    max_transfer_bytes: StrictInt = Field(default=1024 * 1024, gt=0, le=10 * 1024 * 1024)
    spending_policy: SandcoverySpendingPolicy = SandcoverySpendingPolicy.FREE_ONLY
    max_estimated_micro_usd: StrictInt | None = Field(default=None, ge=0, le=1_000_000)
    approval_id: UUID | None = None
    action_id: UUID | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=255)

    @model_validator(mode="after")
    def require_matching_investigation_and_ttl_bounds(self) -> "SandcoveryRemoteExecutionRequest":
        if self.manifest.investigation_id != self.investigation_id:
            raise ValueError("manifest.investigation_id must match request investigation_id")
        if self.ttl_seconds > self.max_permitted_ttl_seconds:
            raise ValueError("ttl_seconds cannot exceed max_permitted_ttl_seconds")
        if (
            self.spending_policy == SandcoverySpendingPolicy.PAID_EXPLICITLY_AUTHORIZED
            and (self.max_estimated_micro_usd is None or self.max_estimated_micro_usd <= 0)
        ):
            raise ValueError(
                "PAID_EXPLICITLY_AUTHORIZED requires a positive max_estimated_micro_usd ceiling"
            )
        return self


class LocalRemoteComparisonReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: ComparisonOutcome
    canonical_input_sha256: str = Field(pattern=SHA256_PATTERN)
    local_output_sha256: str = Field(pattern=SHA256_PATTERN)
    remote_output_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    output_hash_equal: bool
    local_metrics: dict[str, JsonValue]
    remote_metrics: dict[str, JsonValue] = Field(default_factory=dict)
    metric_deltas: dict[str, float] = Field(default_factory=dict)
    mismatch_reasons: tuple[str, ...] = ()


class SandcoveryWorkloadExecutionReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: UUID
    investigation_id: UUID
    sandbox_id: str | None = None
    provider: str | None = None
    slug: str
    egress_policy: str = Field(min_length=1, max_length=500)
    is_geospatial_raster_analysis: Literal[False] = False
    ttl_seconds: StrictInt = Field(ge=60, le=86400)
    started_at: utc_datetime
    completed_at: utc_datetime
    duration_seconds: float = Field(ge=0.0)
    exit_code: int | None = None
    cleanup_status: str = Field(min_length=1, max_length=100)
    remote_python_version: str | None = None
    input_sha256: str = Field(pattern=SHA256_PATTERN)
    remote_input_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    output_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    downloaded_output_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    data_designation: DataDesignation
    comparison: LocalRemoteComparisonReport
    provenance: WorkloadProvenance
    evidence_ids: tuple[UUID, ...] = ()
    cost_estimate_hourly_micro_usd: int | None = Field(default=None, ge=0)
    cost_estimate_ttl_micro_usd: int | None = Field(default=None, ge=0)
    preflight: SandcoveryPreflightDecision | None = None
