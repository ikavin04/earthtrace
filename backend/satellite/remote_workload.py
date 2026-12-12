"""Phase 5 Sandcovery isolated remote workload execution, integrity, and comparison service."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import platform
import shlex
import sys
from typing import Any, Callable
from uuid import UUID, uuid4

from pydantic import ValidationError

from evidence.ledger import EvidenceLedger
from satellite.remote_manifest_workload import canonical_json_bytes, evaluate_manifest_bytes
from satellite.sandcovery_runner import (
    DEFAULT_SLUG,
    SandcoveryAPIError,
    SandcoveryError,
    SandcoveryExecutionService,
)
from services.approval import ApprovalVerificationService
from services.audit import AuditEventService
from services.reliability_supervisor import (
    CircuitBreakerConfig,
    FailureCategory,
    OperationContext,
    ReliabilityError,
    ReliabilitySupervisor,
    RetryPolicy,
)
from services.security_policy_supervisor import SecurityPolicySupervisor
from shared.contracts import (
    AuditActorType,
    AuditEvent,
    AuditEventType,
    CanonicalAction,
    ComparisonOutcome,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    ExecutionEnvironment,
    LocalRemoteComparisonReport,
    SandcoveryCapacityType,
    SandcoveryEstimateCandidate,
    SandcoveryPreflightDecision,
    SandcoveryRemoteExecutionRequest,
    SandcoverySpendingPolicy,
    SandcoveryWorkloadExecutionReport,
    SourceProvenance,
    StandardError,
    WorkloadIdentity,
    WorkloadInputMetadata,
    WorkloadOutputMetadata,
    WorkloadProvenance,
)

WORKLOAD_SCRIPT_PATH = Path(__file__).with_name("remote_manifest_workload.py")
REMOTE_SCRIPT_PATH = "/workspace/workload.py"
REMOTE_MANIFEST_PATH = "/workspace/manifest.json"
REMOTE_OUTPUT_PATH = "/workspace/output.json"


class RemoteWorkloadExecutionError(RuntimeError):
    """Structured Phase 5 remote workload / integrity / comparison error."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        investigation_id: UUID | None = None,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.error = StandardError(
            code=code,
            message=message,
            retryable=retryable,
            component="sandcovery_phase5",
            investigation_id=investigation_id,
            details=details or {},
        )
        super().__init__(message)


def _classify_sandcovery_exception(
    exc: Exception,
) -> tuple[FailureCategory, str, float | None]:
    if isinstance(exc, SandcoveryAPIError):
        code = f"SANDCOVERY.{exc.error_code or exc.status_code}"
        if exc.status_code == 429:
            if exc.error_code == "concurrency_limit_reached":
                return FailureCategory.RESOURCE_LIMIT, code, None
            return FailureCategory.RATE_LIMITED, code, exc.retry_after_seconds
        if exc.status_code in {401, 403}:
            return FailureCategory.AUTHENTICATION, code, None
        if exc.status_code in {400, 402, 404, 409, 413, 422}:
            if exc.status_code == 413:
                return FailureCategory.RESOURCE_LIMIT, code, None
            return FailureCategory.INVALID_INPUT, code, None
        if exc.status_code >= 500:
            return FailureCategory.TRANSIENT, code, None
    if isinstance(exc, TimeoutError):
        return FailureCategory.TIMEOUT, "SANDCOVERY.TIMEOUT", None
    if isinstance(exc, RemoteWorkloadExecutionError):
        c = exc.error.code
        if "HASH" in c or "INVALID" in c or "MISMATCH" in c:
            return FailureCategory.INVALID_OUTPUT, c, None
        return FailureCategory.PERMANENT, c, None
    if isinstance(exc, SandcoveryError):
        msg = str(exc).lower()
        if "timed out" in msg or "timeout" in msg:
            return FailureCategory.TIMEOUT, "SANDCOVERY.TIMEOUT", None
        return FailureCategory.PROVIDER_UNAVAILABLE, "SANDCOVERY.ERROR", None
    if isinstance(exc, ValueError):
        return FailureCategory.INVALID_INPUT, "SANDCOVERY.INVALID_INPUT", None
    return FailureCategory.UNKNOWN, "SANDCOVERY.UNKNOWN", None


def compare_local_and_remote_results(
    *,
    canonical_input_sha256: str,
    local_envelope: dict[str, Any],
    local_output_bytes: bytes,
    remote_envelope: dict[str, Any] | None,
    remote_output_bytes: bytes | None,
    remote_exit_code: int | None,
) -> LocalRemoteComparisonReport:
    """Compare canonical local reference metrics/hashes against remote sandbox execution outputs."""
    local_result = local_envelope["result"]
    local_output_sha256 = local_envelope["output_sha256"]

    mismatch_reasons: list[str] = []
    if remote_exit_code != 0:
        mismatch_reasons.append(f"Remote execution exited with status {remote_exit_code}.")
    if remote_envelope is None or remote_output_bytes is None:
        mismatch_reasons.append("Remote execution did not return verified output artifacts.")
        return LocalRemoteComparisonReport(
            outcome=ComparisonOutcome.MISMATCH,
            canonical_input_sha256=canonical_input_sha256,
            local_output_sha256=local_output_sha256,
            remote_output_sha256=None,
            output_hash_equal=False,
            local_metrics=_extract_metrics(local_result),
            remote_metrics={},
            metric_deltas={},
            mismatch_reasons=tuple(mismatch_reasons),
        )

    remote_result = remote_envelope.get("result")
    if not isinstance(remote_result, dict):
        mismatch_reasons.append("Remote output JSON lacked canonical 'result' object.")
        return LocalRemoteComparisonReport(
            outcome=ComparisonOutcome.MISMATCH,
            canonical_input_sha256=canonical_input_sha256,
            local_output_sha256=local_output_sha256,
            remote_output_sha256=hashlib.sha256(remote_output_bytes).hexdigest(),
            output_hash_equal=False,
            local_metrics=_extract_metrics(local_result),
            remote_metrics={},
            metric_deltas={},
            mismatch_reasons=tuple(mismatch_reasons),
        )

    actual_remote_output_sha256 = hashlib.sha256(remote_output_bytes).hexdigest()
    reported_input_hash = remote_envelope.get("input_sha256")
    if reported_input_hash != canonical_input_sha256:
        mismatch_reasons.append(
            f"Remote input SHA-256 ({reported_input_hash}) differs from local input SHA-256 ({canonical_input_sha256})."
        )
    if remote_result.get("item_hash_digest") != local_result.get("item_hash_digest"):
        mismatch_reasons.append("Remote item hash digest differs from local digest.")

    local_metrics = _extract_metrics(local_result)
    remote_metrics = _extract_metrics(remote_result)
    metric_deltas: dict[str, float] = {}

    for key in ("total_items", "valid_items", "flagged_items"):
        if local_metrics.get(key) != remote_metrics.get(key):
            mismatch_reasons.append(
                f"Integer metric '{key}' mismatch: local={local_metrics.get(key)} vs remote={remote_metrics.get(key)}."
            )

    for key in ("flagged_ratio", "sum_metric", "mean_metric", "max_metric"):
        lv = local_metrics.get(key)
        rv = remote_metrics.get(key)
        if not isinstance(rv, (int, float)) or isinstance(rv, bool) or not math.isfinite(rv):
            mismatch_reasons.append(f"Remote floating metric '{key}' is missing or non-finite.")
            continue
        assert isinstance(lv, (int, float))
        delta = abs(float(lv) - float(rv))
        metric_deltas[key] = round(delta, 12)
        if delta > 1e-9:
            mismatch_reasons.append(
                f"Floating metric '{key}' delta {delta} exceeds tolerance 1e-9."
            )

    output_hash_equal = (actual_remote_output_sha256 == local_output_sha256)
    if mismatch_reasons:
        outcome = ComparisonOutcome.MISMATCH
    elif output_hash_equal:
        outcome = ComparisonOutcome.EXACT_MATCH
    else:
        outcome = ComparisonOutcome.NUMERICALLY_EQUIVALENT

    return LocalRemoteComparisonReport(
        outcome=outcome,
        canonical_input_sha256=canonical_input_sha256,
        local_output_sha256=local_output_sha256,
        remote_output_sha256=actual_remote_output_sha256,
        output_hash_equal=output_hash_equal,
        local_metrics=local_metrics,
        remote_metrics=remote_metrics,
        metric_deltas=metric_deltas,
        mismatch_reasons=tuple(mismatch_reasons),
    )


def _extract_metrics(result: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "total_items",
        "valid_items",
        "flagged_items",
        "flagged_ratio",
        "sum_metric",
        "mean_metric",
        "max_metric",
        "item_hash_digest",
    )
    return {k: result.get(k) for k in keys if k in result}


def _is_concrete_slug(slug: str) -> bool:
    """Return True when slug names an explicit provider runtime rather than a router/wildcard."""
    stripped = slug.strip()
    if not stripped or "/" not in stripped or ":" in stripped:
        return False
    provider_part, size_part = stripped.split("/", 1)
    if not provider_part or provider_part.lower() == "sandcovery" or not size_part:
        return False
    if "x" in size_part:
        vcpu_part, mem_part = size_part.split("x", 1)
        if vcpu_part.lower() == "n" or mem_part.lower() == "n":
            return False
    return True


def _slug_matches_pattern(candidate_provider: str, candidate_slug: str, requested_slug: str) -> bool:
    """Ensure candidate runtime matches requested provider and vCPU/memory runtime spec."""
    base_slug = requested_slug.split(":", 1)[0].strip()
    if "/" not in base_slug or "/" not in candidate_slug:
        return False
    req_provider, req_size = base_slug.split("/", 1)
    cand_provider, cand_size = candidate_slug.split("/", 1)
    if candidate_provider.lower() != cand_provider.lower():
        return False
    if req_provider.lower() != "sandcovery" and candidate_provider.lower() != req_provider.lower():
        return False
    if "x" not in req_size or "x" not in cand_size:
        return cand_size == req_size
    req_vcpu, req_mem = req_size.split("x", 1)
    cand_vcpu, cand_mem = cand_size.split("x", 1)
    if req_vcpu != "n" and cand_vcpu != req_vcpu:
        return False
    if req_mem != "n":
        try:
            if abs(float(cand_mem) - float(req_mem)) > 1e-6:
                return False
        except ValueError:
            return cand_mem == req_mem
    return True


def _candidate_matches_slug(candidate: SandcoveryEstimateCandidate, requested_slug: str) -> bool:
    """Ensure estimate candidate matches requested provider and vCPU/memory runtime spec."""
    return _slug_matches_pattern(candidate.provider, candidate.slug, requested_slug)


def validate_estimate_and_enforce_policy(
    estimate_payload: dict[str, Any],
    *,
    request: SandcoveryRemoteExecutionRequest,
    allow_paid_policies: bool,
    max_permitted_ttl_seconds: int = 300,
) -> SandcoveryPreflightDecision:
    """Strictly validate Sandcovery /estimates response and enforce spending & capacity policy."""
    if request.ttl_seconds < 60 or request.ttl_seconds > min(max_permitted_ttl_seconds, request.max_permitted_ttl_seconds):
        raise RemoteWorkloadExecutionError(
            "SANDCOVERY.TTL_EXCEEDED",
            f"Requested TTL {request.ttl_seconds}s exceeds permitted ceiling.",
            investigation_id=request.investigation_id,
        )

    if request.selected_slug is not None:
        if not _is_concrete_slug(request.selected_slug) or not _slug_matches_pattern(
            request.selected_slug.split("/", 1)[0],
            request.selected_slug,
            request.slug,
        ):
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.ESTIMATE_RUNTIME_MISMATCH",
                f"Selected runtime '{request.selected_slug}' must be a concrete runtime compatible with '{request.slug}'.",
                investigation_id=request.investigation_id,
            )

    if request.spending_policy == SandcoverySpendingPolicy.PAID_EXPLICITLY_AUTHORIZED:
        if not allow_paid_policies:
            raise RemoteWorkloadExecutionError(
                "COST.PAID_POLICY_DISABLED",
                "Paid capacity policy is disabled on this Sandcovery service instance.",
                investigation_id=request.investigation_id,
            )
        if request.max_estimated_micro_usd is None or request.max_estimated_micro_usd <= 0:
            raise RemoteWorkloadExecutionError(
                "COST.PAID_AUTHORIZATION_REQUIRED",
                "PAID_EXPLICITLY_AUTHORIZED requires a positive max_estimated_micro_usd limit.",
                investigation_id=request.investigation_id,
            )

    if not isinstance(estimate_payload, dict) or not isinstance(estimate_payload.get("data"), list):
        raise RemoteWorkloadExecutionError(
            "SANDCOVERY.INVALID_ESTIMATE",
            "Sandcovery /estimates response must be an object containing a non-empty 'data' list.",
            investigation_id=request.investigation_id,
        )
    raw_candidates = estimate_payload["data"]
    if not raw_candidates:
        raise RemoteWorkloadExecutionError(
            "SANDCOVERY.INVALID_ESTIMATE",
            "Sandcovery /estimates returned no candidate pricing or capacity options.",
            investigation_id=request.investigation_id,
        )

    parsed_candidates: list[SandcoveryEstimateCandidate] = []
    for index, raw_item in enumerate(raw_candidates):
        if not isinstance(raw_item, dict):
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.INVALID_ESTIMATE",
                f"Estimate candidate [{index}] must be a JSON object.",
                investigation_id=request.investigation_id,
            )
        try:
            candidate = SandcoveryEstimateCandidate.model_validate(raw_item)
        except ValidationError as exc:
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.INVALID_ESTIMATE",
                f"Estimate candidate [{index}] failed schema validation (missing/invalid capacity, TTL price, or runtime fields).",
                investigation_id=request.investigation_id,
            ) from exc
        parsed_candidates.append(candidate)

    compatible = [
        c
        for c in parsed_candidates
        if _candidate_matches_slug(c, request.slug) and _is_concrete_slug(c.slug)
    ]
    if request.selected_slug is not None:
        compatible = [c for c in compatible if c.slug.lower() == request.selected_slug.lower()]

    if not compatible:
        raise RemoteWorkloadExecutionError(
            "SANDCOVERY.ESTIMATE_RUNTIME_MISMATCH",
            f"No concrete Sandcovery estimate candidate matches requested runtime '{request.selected_slug or request.slug}'.",
            investigation_id=request.investigation_id,
        )

    seen_runtime_keys: set[tuple[str, str]] = set()
    for cand in compatible:
        runtime_key = (cand.provider.lower(), cand.slug.lower())
        if runtime_key in seen_runtime_keys:
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.AMBIGUOUS_ESTIMATE",
                f"Conflicting duplicate estimate entries returned for runtime '{cand.slug}'.",
                investigation_id=request.investigation_id,
            )
        seen_runtime_keys.add(runtime_key)

    if request.spending_policy in {
        SandcoverySpendingPolicy.FREE_ONLY,
        SandcoverySpendingPolicy.PAID_DISABLED,
    }:
        # Require pure ['free'] capacity with zero paid fallback ('sandcovery' or 'own').
        pure_free = [c for c in compatible if c.capacity == (SandcoveryCapacityType.FREE,)]
        if not pure_free:
            observed_caps = sorted({cap.value for c in compatible for cap in c.capacity})
            if request.spending_policy == SandcoverySpendingPolicy.PAID_DISABLED:
                raise RemoteWorkloadExecutionError(
                    "COST.PAID_CAPACITY_DISABLED",
                    f"PAID_DISABLED policy rejected non-free candidate capacity {observed_caps}.",
                    investigation_id=request.investigation_id,
                )
            raise RemoteWorkloadExecutionError(
                "COST.FREE_CAPACITY_REQUIRED",
                f"FREE_ONLY policy rejected estimate capacity {observed_caps}; verified pure 'free' capacity is required.",
                investigation_id=request.investigation_id,
            )
        chosen = sorted(
            pure_free,
            key=lambda c: (c.ttl_micro_usd, c.hourly_micro_usd, c.provider.lower(), c.slug),
        )[0]
        return SandcoveryPreflightDecision(
            spending_policy=request.spending_policy,
            selected_provider=chosen.provider,
            selected_slug=chosen.slug,
            selected_capacity=chosen.capacity,
            primary_capacity=chosen.capacity[0],
            hourly_micro_usd=chosen.hourly_micro_usd,
            ttl_micro_usd=chosen.ttl_micro_usd,
            rate_card_version=chosen.rate_card_version,
            max_estimated_micro_usd=request.max_estimated_micro_usd,
        )

    # PAID_EXPLICITLY_AUTHORIZED: prefer pure free within cap; else deterministic lowest-cost within cap.
    assert request.max_estimated_micro_usd is not None
    within_cap = [c for c in compatible if c.ttl_micro_usd <= request.max_estimated_micro_usd]
    if not within_cap:
        min_observed = min(c.ttl_micro_usd for c in compatible)
        raise RemoteWorkloadExecutionError(
            "COST.ESTIMATE_EXCEEDS_AUTHORIZED_CEILING",
            (
                f"Estimated TTL cost ({min_observed} micro-USD) exceeds human-approved "
                f"ceiling ({request.max_estimated_micro_usd} micro-USD)."
            ),
            investigation_id=request.investigation_id,
        )

    free_within_cap = [c for c in within_cap if c.capacity == (SandcoveryCapacityType.FREE,)]
    if free_within_cap:
        chosen = sorted(
            free_within_cap,
            key=lambda c: (c.ttl_micro_usd, c.hourly_micro_usd, c.provider.lower(), c.slug),
        )[0]
    else:
        ordered = sorted(
            within_cap,
            key=lambda c: (c.ttl_micro_usd, c.hourly_micro_usd, c.provider.lower(), c.slug),
        )
        best_cost = (ordered[0].ttl_micro_usd, ordered[0].hourly_micro_usd)
        tied_lowest = [
            c for c in ordered if (c.ttl_micro_usd, c.hourly_micro_usd) == best_cost
        ]
        if request.selected_slug is None and len(tied_lowest) > 1:
            tied_slugs = sorted(c.slug for c in tied_lowest)
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.AMBIGUOUS_ESTIMATE",
                (
                    f"Multiple compatible runtimes {tied_slugs} tied at lowest estimated cost "
                    f"({best_cost[0]} micro-USD); specify a concrete slug or selected_slug."
                ),
                investigation_id=request.investigation_id,
            )
        chosen = ordered[0]

    return SandcoveryPreflightDecision(
        spending_policy=request.spending_policy,
        selected_provider=chosen.provider,
        selected_slug=chosen.slug,
        selected_capacity=chosen.capacity,
        primary_capacity=chosen.capacity[0],
        hourly_micro_usd=chosen.hourly_micro_usd,
        ttl_micro_usd=chosen.ttl_micro_usd,
        rate_card_version=chosen.rate_card_version,
        max_estimated_micro_usd=request.max_estimated_micro_usd,
    )


def _describe_egress_policy(slug: str, provider: str | None) -> str:
    resolved_provider = (provider or slug.split("/", 1)[0]).lower()
    if resolved_provider == "ec2":
        return "allow_all (ec2 provider limitation: deny_all and allowlist egress are not enforced by ec2)"
    return "provider_default (egress restriction depends on selected provider capabilities)"


class SandcoveryRemoteWorkloadService:
    """Coordinate approved Sandcovery file-transfer execution, verification, cleanup, and comparison."""

    def __init__(
        self,
        *,
        ledger: EvidenceLedger,
        audit: AuditEventService,
        approvals: ApprovalVerificationService,
        security: SecurityPolicySupervisor,
        reliability: ReliabilitySupervisor,
        runner_factory: Callable[..., SandcoveryExecutionService] = SandcoveryExecutionService,
        retry_policy: RetryPolicy | None = None,
        allow_paid_policies: bool = False,
        max_permitted_ttl_seconds: int = 300,
    ) -> None:
        if max_permitted_ttl_seconds < 60 or max_permitted_ttl_seconds > 300:
            raise ValueError("max_permitted_ttl_seconds must be within 60..300.")
        self._ledger = ledger
        self._audit = audit
        self._approvals = approvals
        self._security = security
        self._reliability = reliability
        self._runner_factory = runner_factory
        self._allow_paid_policies = allow_paid_policies
        self._max_permitted_ttl_seconds = max_permitted_ttl_seconds
        self._retry_policy = retry_policy or RetryPolicy(
            max_attempts=2,
            base_delay_seconds=0.1,
            max_delay_seconds=2.0,
            max_elapsed_seconds=30.0,
            max_retry_after_seconds=5.0,
            jitter_fraction=0.0,
            timeout_seconds=120.0,
        )
        self._reliability.circuit_breaker(
            "sandcovery_api",
            CircuitBreakerConfig(failure_threshold=3, recovery_timeout_seconds=30.0),
        )

    def build_approval_action(
        self,
        request: SandcoveryRemoteExecutionRequest,
        *,
        selected_slug: str | None = None,
    ) -> CanonicalAction:
        """Build canonical action parameters binding approval to manifest, runtime, TTL, and cost cap."""
        manifest_bytes = canonical_json_bytes(request.manifest.model_dump(mode="json"))
        manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
        resolved_selected_slug = selected_slug or request.selected_slug or request.slug
        return self._approvals.create_action(
            investigation_id=request.investigation_id,
            action_type="sandcovery.execute_manifest",
            action_id=request.action_id,
            canonical_parameters={
                "manifest_sha256": manifest_sha256,
                "slug": request.slug,
                "selected_slug": resolved_selected_slug,
                "ttl_seconds": request.ttl_seconds,
                "max_permitted_ttl_seconds": request.max_permitted_ttl_seconds,
                "spending_policy": request.spending_policy.value,
                "max_estimated_micro_usd": request.max_estimated_micro_usd,
                "data_designation": request.manifest.data_designation.value,
                "max_transfer_bytes": request.max_transfer_bytes,
            },
        )

    def _run_preflight(
        self,
        runner: SandcoveryExecutionService,
        request: SandcoveryRemoteExecutionRequest,
    ) -> SandcoveryPreflightDecision:
        try:
            estimate_payload = runner.estimate_cost(
                slug=request.slug,
                ttl_seconds=request.ttl_seconds,
            )
        except Exception as exc:
            self._audit.append(
                AuditEvent(
                    investigation_id=request.investigation_id,
                    actor="sandcovery_cost_guard",
                    actor_type=AuditActorType.SYSTEM,
                    event_type=AuditEventType.SECURITY_DECISION,
                    details={
                        "decision": "DENIED",
                        "reason_code": "SANDCOVERY.ESTIMATE_UNAVAILABLE",
                        "spending_policy": request.spending_policy.value,
                        "requested_slug": request.slug,
                        "ttl_seconds": request.ttl_seconds,
                    },
                )
            )
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.ESTIMATE_UNAVAILABLE",
                f"Preflight cost estimate could not be obtained before sandbox creation: {exc}",
                investigation_id=request.investigation_id,
            ) from exc

        try:
            return validate_estimate_and_enforce_policy(
                estimate_payload,
                request=request,
                allow_paid_policies=self._allow_paid_policies,
                max_permitted_ttl_seconds=self._max_permitted_ttl_seconds,
            )
        except RemoteWorkloadExecutionError as exc:
            self._audit.append(
                AuditEvent(
                    investigation_id=request.investigation_id,
                    actor="sandcovery_cost_guard",
                    actor_type=AuditActorType.SYSTEM,
                    event_type=AuditEventType.SECURITY_DECISION,
                    details={
                        "decision": "DENIED",
                        "reason_code": exc.error.code,
                        "spending_policy": request.spending_policy.value,
                        "requested_slug": request.slug,
                        "selected_slug": request.selected_slug,
                        "ttl_seconds": request.ttl_seconds,
                    },
                )
            )
            raise

    def preflight_estimate(
        self,
        request: SandcoveryRemoteExecutionRequest,
    ) -> SandcoveryPreflightDecision:
        """Fetch /estimates and resolve concrete runtime & cost compliance without spending approval."""
        with self._runner_factory(
            slug=request.slug,
            ttl_seconds=request.ttl_seconds,
            execution_timeout_seconds=request.execution_timeout_seconds,
        ) as runner:
            return self._run_preflight(runner, request)

    def execute_and_compare(
        self,
        request: SandcoveryRemoteExecutionRequest,
        *,
        require_human_approval: bool = True,
    ) -> SandcoveryWorkloadExecutionReport:
        """Verify approval, run local reference + Sandcovery remote workload, compare, and persist."""
        if not self._ledger.investigation_exists(request.investigation_id):
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.INVESTIGATION_NOT_FOUND",
                "Cannot execute remote workload for an unknown investigation.",
                investigation_id=request.investigation_id,
            )

        manifest_dict = request.manifest.model_dump(mode="json")
        self._security.assert_no_secrets(
            manifest_dict,
            investigation_id=request.investigation_id,
        )
        manifest_bytes = canonical_json_bytes(manifest_dict)
        if len(manifest_bytes) > request.max_transfer_bytes:
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.PAYLOAD_TOO_LARGE",
                f"Manifest bytes ({len(manifest_bytes)}) exceed max_transfer_bytes ({request.max_transfer_bytes}).",
                investigation_id=request.investigation_id,
            )
        script_bytes = WORKLOAD_SCRIPT_PATH.read_bytes()
        if len(script_bytes) > request.max_transfer_bytes:
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.SCRIPT_TOO_LARGE",
                "Remote workload script exceeds max_transfer_bytes.",
                investigation_id=request.investigation_id,
            )

        if request.ttl_seconds > self._max_permitted_ttl_seconds:
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.TTL_EXCEEDED",
                f"Requested TTL {request.ttl_seconds}s exceeds service limit ({self._max_permitted_ttl_seconds}s).",
                investigation_id=request.investigation_id,
            )

        if request.spending_policy == SandcoverySpendingPolicy.PAID_EXPLICITLY_AUTHORIZED:
            if not self._allow_paid_policies:
                raise RemoteWorkloadExecutionError(
                    "COST.PAID_POLICY_DISABLED",
                    "Paid capacity policy is disabled by backend configuration.",
                    investigation_id=request.investigation_id,
                )
            if not require_human_approval or request.approval_id is None:
                raise RemoteWorkloadExecutionError(
                    "COST.PAID_AUTHORIZATION_REQUIRED",
                    "PAID_EXPLICITLY_AUTHORIZED requires backend-verified human approval (cannot be bypassed).",
                    investigation_id=request.investigation_id,
                )

        action = self.build_approval_action(request)
        if require_human_approval and request.approval_id is None:
            raise RemoteWorkloadExecutionError(
                "APPROVAL.REQUIRED",
                "Remote Sandcovery execution requires a verified human approval_id.",
                investigation_id=request.investigation_id,
            )

        initial_preflight: SandcoveryPreflightDecision | None = None
        if require_human_approval and request.approval_id is not None:
            # Verify parameter binding, investigation, expiry, and replay state non-destructively first.
            self._approvals.inspect_approval(action=action, approval_id=request.approval_id)
            # Perform initial estimate & cost-policy preflight BEFORE consuming single-use approval.
            initial_preflight = self.preflight_estimate(request)

        def _run_protected() -> SandcoveryWorkloadExecutionReport:
            if request.idempotency_key:
                op_key = f"sandcovery:{request.investigation_id}:{request.idempotency_key}"
                result_dict = self._reliability.execute_idempotent(
                    OperationContext(
                        operation_name="sandcovery.execute_manifest",
                        component="sandcovery_phase5",
                        investigation_id=request.investigation_id,
                        idempotency_key=op_key,
                        consequential=True,
                    ),
                    {
                        "action_hash": action.action_hash,
                        "slug": request.slug,
                        "selected_slug": (
                            initial_preflight.selected_slug
                            if initial_preflight is not None
                            else (request.selected_slug or request.slug)
                        ),
                        "ttl_seconds": request.ttl_seconds,
                    },
                    lambda: self._execute_core(
                        request=request,
                        manifest_bytes=manifest_bytes,
                        script_bytes=script_bytes,
                        stable_idempotency_key=f"et-{request.idempotency_key}"[:250],
                        initial_preflight=initial_preflight,
                    ).model_dump(mode="json"),
                )
                return SandcoveryWorkloadExecutionReport.model_validate(result_dict)

            return self._execute_core(
                request=request,
                manifest_bytes=manifest_bytes,
                script_bytes=script_bytes,
                stable_idempotency_key=f"et-{request.manifest.run_id}",
                initial_preflight=initial_preflight,
            )

        if require_human_approval and request.approval_id is not None:
            return self._approvals.dispatch_approved_action(
                action=action,
                approval_id=request.approval_id,
                dispatcher=lambda _snapshot: _run_protected(),
            )
        return _run_protected()

    def _execute_core(
        self,
        *,
        request: SandcoveryRemoteExecutionRequest,
        manifest_bytes: bytes,
        script_bytes: bytes,
        stable_idempotency_key: str,
        initial_preflight: SandcoveryPreflightDecision | None = None,
    ) -> SandcoveryWorkloadExecutionReport:
        started_at = datetime.now(timezone.utc)
        input_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
        local_envelope, local_output_bytes = evaluate_manifest_bytes(manifest_bytes)

        sandbox_id: str | None = None
        provider: str | None = None
        sandbox_slug: str = initial_preflight.selected_slug if initial_preflight else (request.selected_slug or request.slug)
        cleanup_status = "not_needed"
        cleanup_errors: list[str] = []
        preflight: SandcoveryPreflightDecision | None = None
        remote_input_sha256: str | None = None
        remote_output_bytes: bytes | None = None
        downloaded_output_sha256: str | None = None
        remote_envelope: dict[str, Any] | None = None
        remote_exit_code: int | None = None
        remote_python_version: str | None = None
        remote_error: Exception | None = None

        with self._runner_factory(
            slug=sandbox_slug,
            ttl_seconds=request.ttl_seconds,
            execution_timeout_seconds=request.execution_timeout_seconds,
        ) as runner:
            try:
                # Revalidate estimate & policy immediately before create_sandbox (TOCTOU drift guard).
                preflight = self._run_preflight(runner, request)
                if initial_preflight is not None and preflight.selected_slug != initial_preflight.selected_slug:
                    self._audit.append(
                        AuditEvent(
                            investigation_id=request.investigation_id,
                            actor="sandcovery_cost_guard",
                            actor_type=AuditActorType.SYSTEM,
                            event_type=AuditEventType.SECURITY_DECISION,
                            details={
                                "decision": "DENIED",
                                "reason_code": "SANDCOVERY.RUNTIME_SELECTION_DRIFT",
                                "initial_selected_slug": initial_preflight.selected_slug,
                                "revalidated_selected_slug": preflight.selected_slug,
                            },
                        )
                    )
                    raise RemoteWorkloadExecutionError(
                        "SANDCOVERY.RUNTIME_SELECTION_DRIFT",
                        (
                            f"Selected runtime drifted between preflight ({initial_preflight.selected_slug}) "
                            f"and execution ({preflight.selected_slug}) before sandbox creation."
                        ),
                        investigation_id=request.investigation_id,
                    )
                sandbox_slug = preflight.selected_slug

                sandbox, _ = self._reliability.execute_with_recovery(
                    OperationContext(
                        operation_name="sandcovery.create_sandbox",
                        component="sandcovery",
                        investigation_id=request.investigation_id,
                        provider_name="sandcovery_api",
                    ),
                    lambda: runner.create_sandbox(
                        slug=preflight.selected_slug,
                        idempotency_key=stable_idempotency_key,
                        spending_policy=preflight.spending_policy,
                        preflight_decision=preflight,
                    ),
                    policy=self._retry_policy,
                    classifier=_classify_sandcovery_exception,
                )
                sandbox_id = sandbox.sandbox_id
                provider = sandbox.provider
                if sandbox.status != "running":
                    sandbox = runner.wait_until_running(sandbox_id)
                provider = sandbox.provider or provider
                sandbox_slug = sandbox.slug or sandbox_slug

                runner.upload_file(
                    sandbox_id,
                    REMOTE_SCRIPT_PATH,
                    script_bytes,
                    max_bytes=request.max_transfer_bytes,
                )
                runner.upload_file(
                    sandbox_id,
                    REMOTE_MANIFEST_PATH,
                    manifest_bytes,
                    max_bytes=request.max_transfer_bytes,
                )
                listing = runner.list_files(sandbox_id, "/workspace")
                uploaded_manifest_entry = next(
                    (
                        item
                        for item in listing
                        if item.get("name") == "manifest.json" or item.get("path") == REMOTE_MANIFEST_PATH
                    ),
                    None,
                )
                if (
                    uploaded_manifest_entry is not None
                    and uploaded_manifest_entry.get("size_bytes") is not None
                    and uploaded_manifest_entry["size_bytes"] != len(manifest_bytes)
                ):
                    raise RemoteWorkloadExecutionError(
                        "SANDCOVERY.TRANSFER_SIZE_MISMATCH",
                        "Remote uploaded manifest byte size did not match local manifest.",
                        investigation_id=request.investigation_id,
                    )

                command = (
                    f"python3 {shlex.quote(REMOTE_SCRIPT_PATH)} "
                    f"--input {shlex.quote(REMOTE_MANIFEST_PATH)} "
                    f"--output {shlex.quote(REMOTE_OUTPUT_PATH)}"
                )
                exec_res = runner.execute_command(sandbox_id, command)
                remote_exit_code = exec_res["exit_code"]
                if remote_exit_code == 0:
                    try:
                        parsed_stdout = json.loads(exec_res["stdout"])
                    except ValueError as exc:
                        raise RemoteWorkloadExecutionError(
                            "SANDCOVERY.INVALID_REMOTE_STDOUT",
                            "Remote workload stdout is not valid JSON.",
                            investigation_id=request.investigation_id,
                        ) from exc
                    if not isinstance(parsed_stdout, dict) or parsed_stdout.get("status") != "success":
                        raise RemoteWorkloadExecutionError(
                            "SANDCOVERY.INVALID_REMOTE_STDOUT",
                            "Remote workload stdout did not report status='success'.",
                            investigation_id=request.investigation_id,
                        )
                    remote_input_sha256 = parsed_stdout.get("input_sha256")
                    remote_python_version = (
                        str(parsed_stdout["runtime_version"])
                        if parsed_stdout.get("runtime_version")
                        else None
                    )
                    if remote_input_sha256 != input_sha256:
                        raise RemoteWorkloadExecutionError(
                            "SANDCOVERY.INPUT_HASH_MISMATCH",
                            "Remote input hash differed from staged local manifest hash.",
                            investigation_id=request.investigation_id,
                        )

                    remote_output_bytes = runner.download_file(
                        sandbox_id,
                        REMOTE_OUTPUT_PATH,
                        max_bytes=request.max_transfer_bytes,
                    )
                    downloaded_output_sha256 = hashlib.sha256(remote_output_bytes).hexdigest()
                    if downloaded_output_sha256 != parsed_stdout.get("output_sha256"):
                        raise RemoteWorkloadExecutionError(
                            "SANDCOVERY.OUTPUT_HASH_MISMATCH",
                            "Downloaded remote output SHA-256 did not match workload stdout digest.",
                            investigation_id=request.investigation_id,
                        )
                    try:
                        parsed_output_file = json.loads(remote_output_bytes.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError) as exc:
                        raise RemoteWorkloadExecutionError(
                            "SANDCOVERY.INVALID_REMOTE_OUTPUT_FILE",
                            "Downloaded output file is not valid UTF-8 JSON.",
                            investigation_id=request.investigation_id,
                        ) from exc
                    if not isinstance(parsed_output_file, dict):
                        raise RemoteWorkloadExecutionError(
                            "SANDCOVERY.INVALID_REMOTE_OUTPUT_FILE",
                            "Downloaded output JSON must be an object.",
                            investigation_id=request.investigation_id,
                        )
                    remote_envelope = {
                        **parsed_stdout,
                        "result": parsed_output_file,
                    }
            except Exception as exc:
                remote_error = exc
            finally:
                if sandbox_id is not None:
                    cleanup_status = "failed"
                    for target_path in (REMOTE_OUTPUT_PATH, REMOTE_MANIFEST_PATH, REMOTE_SCRIPT_PATH):
                        try:
                            runner.delete_file(sandbox_id, target_path)
                        except Exception:
                            # Sandbox deletion below destroys ephemeral root volume; record only destroy errors as fatal cleanup failure.
                            pass
                    try:
                        runner.destroy_sandbox(sandbox_id)
                        cleanup_status = "succeeded"
                    except Exception as exc:
                        cleanup_errors.append(str(exc))

        completed_at = datetime.now(timezone.utc)
        duration_seconds = max(0.0, (completed_at - started_at).total_seconds())
        egress_policy = _describe_egress_policy(sandbox_slug, provider)

        if cleanup_status == "failed":
            self._audit.append(
                AuditEvent(
                    investigation_id=request.investigation_id,
                    actor="sandcovery_remote_workload_service",
                    actor_type=AuditActorType.SYSTEM,
                    event_type=AuditEventType.FAILURE_AND_RECOVERY,
                    details={
                        "sandbox_id": sandbox_id,
                        "cleanup_status": cleanup_status,
                        "cleanup_errors": cleanup_errors,
                    },
                )
            )

        if remote_error is not None:
            # Always record explicit FAILED/MISSING evidence preserving cleanup status before raising.
            fail_record = self._ledger.append(
                EvidenceRecord(
                    investigation_id=request.investigation_id,
                    evidence_type=EvidenceType.TOOL,
                    provenance=SourceProvenance(
                        source="Sandcovery Remote Execution Service",
                        source_file_reference=f"sandcovery:{sandbox_id or stable_idempotency_key}",
                        retrieval_timestamp=completed_at,
                    ),
                    observation_or_exact_text=(
                        f"Sandcovery remote execution failed (cleanup_status={cleanup_status}): {remote_error}"
                    ),
                    method_and_parameters={
                        "slug": sandbox_slug,
                        "provider": provider,
                        "sandbox_id": sandbox_id,
                        "ttl_seconds": request.ttl_seconds,
                        "cleanup_status": cleanup_status,
                        "egress_policy": egress_policy,
                        "input_sha256": input_sha256,
                    },
                    structured_result={
                        "status": "failed",
                        "cleanup_status": cleanup_status,
                        "error_type": type(remote_error).__name__,
                    },
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                )
            )
            self._audit.append(
                AuditEvent(
                    investigation_id=request.investigation_id,
                    actor="sandcovery_remote_workload_service",
                    actor_type=AuditActorType.SERVICE,
                    event_type=AuditEventType.TOOL_EXECUTED,
                    evidence_ids=(fail_record.evidence_id,),
                    details={
                        "sandbox_id": sandbox_id,
                        "provider": provider,
                        "cleanup_status": cleanup_status,
                        "outcome": "failed",
                    },
                )
            )
            if isinstance(remote_error, RemoteWorkloadExecutionError):
                raise remote_error
            if isinstance(remote_error, ReliabilityError):
                raise remote_error
            if isinstance(remote_error, TimeoutError) or (
                isinstance(remote_error, SandcoveryError)
                and "timed out" in str(remote_error).lower()
            ):
                raise ReliabilityError(
                    "SANDCOVERY.TIMEOUT",
                    f"Sandcovery remote execution timed out (cleanup_status={cleanup_status}): {remote_error}",
                    category=FailureCategory.TIMEOUT,
                    retryable=True,
                    component="sandcovery_phase5",
                    investigation_id=request.investigation_id,
                ) from remote_error
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.REMOTE_EXECUTION_FAILED",
                f"Sandcovery remote workload failed (cleanup_status={cleanup_status}): {remote_error}",
                investigation_id=request.investigation_id,
            ) from remote_error

        comparison = compare_local_and_remote_results(
            canonical_input_sha256=input_sha256,
            local_envelope=local_envelope,
            local_output_bytes=local_output_bytes,
            remote_envelope=remote_envelope,
            remote_output_bytes=remote_output_bytes,
            remote_exit_code=remote_exit_code,
        )

        provenance = WorkloadProvenance(
            workload=WorkloadIdentity(
                workload_id=request.manifest.run_id,
                name="earthtrace_stdlib_manifest_verification",
                version="1.0",
                data_designation=request.manifest.data_designation,
            ),
            source_identifier=f"sandcovery:{provider or 'unknown'}:{sandbox_slug}",
            acquisition_start=started_at,
            acquisition_end=completed_at,
            inputs=(
                WorkloadInputMetadata(
                    input_id=uuid4(),
                    file_name="manifest.json",
                    sha256=input_sha256,
                    byte_size=len(manifest_bytes),
                    media_type="application/json",
                ),
            ),
            outputs=(
                WorkloadOutputMetadata(
                    output_id=uuid4(),
                    file_name="output.json",
                    sha256=downloaded_output_sha256 or local_envelope["output_sha256"],
                    byte_size=len(remote_output_bytes or local_output_bytes),
                    media_type="application/json",
                ),
            ),
            processing_parameters={
                "method": "STDLIB_MANIFEST_THRESHOLD_VERIFICATION",
                "is_geospatial_raster_analysis": False,
                "slug": sandbox_slug,
                "requested_slug": request.slug,
                "selected_slug": preflight.selected_slug if preflight else sandbox_slug,
                "ttl_seconds": request.ttl_seconds,
                "egress_policy": egress_policy,
                "cleanup_status": cleanup_status,
                "comparison_outcome": comparison.outcome.value,
                "local_output_sha256": comparison.local_output_sha256,
                "remote_output_sha256": comparison.remote_output_sha256,
                "preflight": preflight.model_dump(mode="json") if preflight else None,
            },
            environment=ExecutionEnvironment(
                runtime="python3",
                runtime_version=remote_python_version or sys.version.split()[0],
                operating_system=platform.platform(),
                provider=provider,
                sandbox_id=sandbox_id,
                dependency_versions={
                    "local_python": sys.version.split()[0],
                    "remote_python": remote_python_version or "unknown",
                    "stdlib_only": "true",
                },
            ),
        )

        calc_id = uuid4()
        tool_id = uuid4()
        calc_record = EvidenceRecord(
            evidence_id=calc_id,
            investigation_id=request.investigation_id,
            evidence_type=EvidenceType.CALC,
            provenance=SourceProvenance(
                source="EarthTrace Local Reference Manifest Evaluator",
                source_file_reference=f"local-manifest:{request.manifest.run_id}",
                retrieval_timestamp=completed_at,
                relevant_observation_date=completed_at,
            ),
            observation_or_exact_text=(
                f"Local deterministic evaluation on manifest ({request.manifest.data_designation.value}): "
                f"{comparison.local_metrics.get('flagged_items')}/{comparison.local_metrics.get('valid_items')} "
                f"items flagged at threshold {request.manifest.threshold}."
            ),
            method_and_parameters={
                "method": "STDLIB_MANIFEST_THRESHOLD_VERIFICATION",
                "is_geospatial_raster_analysis": False,
                "input_sha256": input_sha256,
                "output_sha256": comparison.local_output_sha256,
            },
            structured_result=comparison.local_metrics,
            verification_status=EvidenceVerificationStatus.UNVERIFIED,
        )
        tool_record = EvidenceRecord(
            evidence_id=tool_id,
            investigation_id=request.investigation_id,
            evidence_type=EvidenceType.TOOL,
            provenance=SourceProvenance(
                source=f"Sandcovery Remote Execution ({provider or 'unknown'})",
                source_file_reference=f"sandcovery:{sandbox_id}",
                retrieval_timestamp=completed_at,
                relevant_observation_date=completed_at,
            ),
            observation_or_exact_text=(
                f"Sandcovery sandbox {sandbox_id} ({sandbox_slug}) executed manifest verification; "
                f"comparison={comparison.outcome.value}, cleanup={cleanup_status}."
            ),
            method_and_parameters=provenance.model_dump(mode="json"),
            structured_result={
                "sandbox_id": sandbox_id,
                "provider": provider,
                "exit_code": remote_exit_code,
                "cleanup_status": cleanup_status,
                "comparison_outcome": comparison.outcome.value,
                "output_hash_equal": comparison.output_hash_equal,
                "egress_policy": egress_policy,
            },
            verification_status=EvidenceVerificationStatus.UNVERIFIED,
            related_evidence_ids=(calc_id,),
            relationships=(
                EvidenceRelationship(
                    related_evidence_id=calc_id,
                    relationship_type=EvidenceRelationshipType.RELATED,
                ),
            ),
        )
        bundle: list[EvidenceRecord] = [calc_record, tool_record]
        if comparison.outcome == ComparisonOutcome.MISMATCH:
            bundle.append(
                EvidenceRecord(
                    evidence_id=uuid4(),
                    investigation_id=request.investigation_id,
                    evidence_type=EvidenceType.CONFLICT,
                    provenance=SourceProvenance(
                        source="EarthTrace Local-vs-Remote Comparator",
                        source_file_reference=f"comparison:{request.manifest.run_id}",
                        retrieval_timestamp=completed_at,
                    ),
                    observation_or_exact_text=(
                        "Local-vs-remote Sandcovery comparison MISMATCH: "
                        + "; ".join(comparison.mismatch_reasons)
                    ),
                    structured_result=comparison.model_dump(mode="json"),
                    verification_status=EvidenceVerificationStatus.CONTRADICTED,
                    related_evidence_ids=(calc_id, tool_id),
                    relationships=(
                        EvidenceRelationship(
                            related_evidence_id=calc_id,
                            relationship_type=EvidenceRelationshipType.CONTRADICTS,
                        ),
                        EvidenceRelationship(
                            related_evidence_id=tool_id,
                            relationship_type=EvidenceRelationshipType.CONTRADICTS,
                        ),
                    ),
                )
            )
        persisted = self._ledger.append_bundle(tuple(bundle))
        evidence_ids = tuple(item.evidence_id for item in persisted)

        self._audit.append(
            AuditEvent(
                investigation_id=request.investigation_id,
                actor="sandcovery_remote_workload_service",
                actor_type=AuditActorType.SERVICE,
                event_type=AuditEventType.TOOL_EXECUTED,
                evidence_ids=evidence_ids,
                details={
                    "sandbox_id": sandbox_id,
                    "provider": provider,
                    "cleanup_status": cleanup_status,
                    "comparison_outcome": comparison.outcome.value,
                    "data_designation": request.manifest.data_designation.value,
                },
            )
        )

        report = SandcoveryWorkloadExecutionReport(
            run_id=request.manifest.run_id,
            investigation_id=request.investigation_id,
            sandbox_id=sandbox_id,
            provider=provider,
            slug=sandbox_slug,
            egress_policy=egress_policy,
            ttl_seconds=request.ttl_seconds,
            started_at=started_at,
            completed_at=completed_at,
            duration_seconds=round(duration_seconds, 3),
            exit_code=remote_exit_code,
            cleanup_status=cleanup_status,
            remote_python_version=remote_python_version,
            input_sha256=input_sha256,
            remote_input_sha256=remote_input_sha256,
            output_sha256=local_envelope["output_sha256"],
            downloaded_output_sha256=downloaded_output_sha256,
            data_designation=request.manifest.data_designation,
            comparison=comparison,
            provenance=provenance,
            evidence_ids=evidence_ids,
            cost_estimate_hourly_micro_usd=preflight.hourly_micro_usd if preflight else None,
            cost_estimate_ttl_micro_usd=preflight.ttl_micro_usd if preflight else None,
            preflight=preflight,
        )
        if comparison.outcome == ComparisonOutcome.MISMATCH:
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.COMPARISON_MISMATCH",
                "Local-vs-remote execution outputs did not match; mismatch preserved as CONFLICT evidence.",
                investigation_id=request.investigation_id,
                details={"comparison_outcome": comparison.outcome.value},
            )
        return report
