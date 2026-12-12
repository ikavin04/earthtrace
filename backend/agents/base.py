"""Shared agent context, tool-permission gating, and adapter protocols."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

from evidence.ledger import EvidenceLedger
from satellite.provider import EarthSearchProvider
from satellite.retrieval import CogAssetRetriever
from services.audit import AuditEventService
from services.approval import ApprovalVerificationService
from services.evidence_policy_validator import EvidencePolicyValidator
from services.human_review import HumanReviewService
from services.investigation_state import InvestigationStateMachine
from services.persistence import SQLiteDatabase
from services.reliability_supervisor import (
    OperationContext,
    ReliabilitySupervisor,
    RetryPolicy,
)
from services.security_policy_supervisor import SecurityPolicySupervisor
from shared.contracts import (
    AgentError,
    AgentIdentity,
    AgentResponsibility,
    AreaOfInterest,
    AuditActorType,
    AuditEvent,
    AuditEventType,
    BoundaryRelation,
    ExecutionMetadata,
    JurisdictionProfile,
)


ROLE_DESCRIPTIONS: dict[AgentResponsibility, str] = {
    AgentResponsibility.INVESTIGATION_ORCHESTRATOR: (
        "Coordinate the complete investigation workflow, dependencies, retries, and state gates."
    ),
    AgentResponsibility.SATELLITE_INTELLIGENCE: (
        "Validate AOIs, discover satellite observations, and retrieve verified imagery."
    ),
    AgentResponsibility.CHANGE_DETECTION: (
        "Run deterministic geospatial processing and record verifiable change calculations."
    ),
    AgentResponsibility.ENVIRONMENTAL_ALTERNATIVE_EXPLANATION: (
        "Generate and evaluate competing non-deforestation hypotheses with supporting/contradicting evidence."
    ),
    AgentResponsibility.JURISDICTION_INTELLIGENCE: (
        "Identify country, administrative area, agencies, and official record systems with provenance."
    ),
    AgentResponsibility.ENVIRONMENTAL_RECORDS: (
        "Inspect official environmental permits and records as untrusted data without fabricating approvals."
    ),
    AgentResponsibility.PUBLIC_RECORDS_PREPARATION: (
        "Prepare human-reviewable public-record request drafts without auto-submission."
    ),
    AgentResponsibility.SKEPTICAL_EVIDENCE_AUDITOR: (
        "Independently challenge claims, calculations, and missing/contradictory evidence using original records."
    ),
    AgentResponsibility.INVESTIGATION_REPORT_AND_ACTION_PLANNER: (
        "Assemble complete, evidence-linked investigation reports with cautious conclusions."
    ),
}


class LanguageReasoner(Protocol):
    """Optional advisory LLM interface used strictly for language reasoning."""

    def refine_text(self, *, role: AgentResponsibility, prompt: str, context: dict[str, object]) -> str: ...


@dataclass(frozen=True)
class JurisdictionDirectoryResult:
    country: str
    administrative_area: str
    authorities: tuple[dict[str, object], ...]
    environmental_agencies: tuple[str, ...]
    public_record_systems: tuple[str, ...]
    source_urls: tuple[str, ...]
    verified: bool
    uncertainty_notes: tuple[str, ...] = ()


class JurisdictionDirectoryAdapter(Protocol):
    """Adapter for querying verified official jurisdiction registries."""

    def lookup(
        self,
        area_of_interest: AreaOfInterest,
        *,
        investigation_id: UUID,
    ) -> JurisdictionDirectoryResult | None: ...


@dataclass(frozen=True)
class RetrievedOfficialDocument:
    document_id: str
    title: str
    authority: str
    source_url: str
    publication_date: datetime | None
    retrieval_date: datetime
    page_numbers: tuple[int, ...]
    exact_quotations: tuple[str, ...]
    raw_text: str
    media_type: str
    project_boundary: AreaOfInterest | None = None
    contradicts_document_id: str | None = None


class OfficialRecordsAdapter(Protocol):
    """Read-only adapter for searching and retrieving official environmental records."""

    def search_records(
        self,
        *,
        area_of_interest: AreaOfInterest,
        jurisdiction: JurisdictionProfile,
        start_date: datetime,
        end_date: datetime,
        investigation_id: UUID,
    ) -> tuple[RetrievedOfficialDocument, ...]: ...


@dataclass
class AgentExecutionContext:
    """Shared deterministic services and security/reliability supervisors for agents."""

    database: SQLiteDatabase
    ledger: EvidenceLedger
    audit: AuditEventService
    state: InvestigationStateMachine
    approvals: ApprovalVerificationService
    human_review: HumanReviewService
    validator: EvidencePolicyValidator
    reliability: ReliabilitySupervisor
    security: SecurityPolicySupervisor
    data_directory: Path
    provider_factory: Callable[[], EarthSearchProvider] = EarthSearchProvider
    retriever_factory: Callable[..., CogAssetRetriever] = CogAssetRetriever
    jurisdiction_adapter: JurisdictionDirectoryAdapter | None = None
    records_adapter: OfficialRecordsAdapter | None = None
    language_reasoner: LanguageReasoner | None = None
    wellknown_service: object | None = None
    sandcovery_service: object | None = None
    retry_policy: RetryPolicy = RetryPolicy()
    cancellation_check: Callable[[UUID], bool] | None = None

    def is_cancelled(self, investigation_id: UUID) -> bool:
        if self.cancellation_check is not None:
            return self.cancellation_check(investigation_id)
        with self.database.transaction(write=False) as connection:
            cp = connection.execute(
                "SELECT cancelled FROM workflow_checkpoints WHERE investigation_id = ?",
                (str(investigation_id),),
            ).fetchone()
            if cp and cp["cancelled"] == 1:
                return True
            inv = connection.execute(
                "SELECT status FROM investigations WHERE investigation_id = ?",
                (str(investigation_id),),
            ).fetchone()
            return bool(inv and inv["status"] == "CANCELLED")

    def authorize_tool(
        self,
        *,
        role: AgentResponsibility,
        tool_name: str,
        investigation_id: UUID,
    ) -> None:
        self.security.authorize_tool(
            role=role,
            tool_name=tool_name,
            investigation_id=investigation_id,
        )
        self.record_audit(
            investigation_id=investigation_id,
            actor=role.value,
            actor_type=AuditActorType.AGENT,
            event_type=AuditEventType.TOOL_SELECTED,
            details={"tool_name": tool_name},
        )

    def run_reliable_tool(
        self,
        *,
        role: AgentResponsibility,
        tool_name: str,
        investigation_id: UUID,
        operation: Callable[[], object],
        provider_name: str | None = None,
        consequential: bool = False,
        idempotency_key: str | None = None,
    ):
        self.authorize_tool(
            role=role,
            tool_name=tool_name,
            investigation_id=investigation_id,
        )
        ctx = OperationContext(
            operation_name=tool_name,
            component=role.value,
            investigation_id=investigation_id,
            provider_name=provider_name,
            consequential=consequential,
            idempotency_key=idempotency_key,
        )
        result, decision = self.reliability.execute_with_recovery(
            ctx,
            operation,
            policy=self.retry_policy,
            cancellation_check=lambda: self.is_cancelled(investigation_id),
        )
        self.record_audit(
            investigation_id=investigation_id,
            actor=role.value,
            actor_type=AuditActorType.AGENT,
            event_type=AuditEventType.TOOL_EXECUTED,
            details={
                "tool_name": tool_name,
                "attempts": len(decision.attempts),
                "fallback_used": decision.fallback_used,
            },
        )
        return result

    def record_audit(
        self,
        *,
        investigation_id: UUID,
        actor: str,
        actor_type: AuditActorType,
        event_type: AuditEventType,
        evidence_ids: tuple[UUID, ...] = (),
        details: dict[str, object] | None = None,
    ) -> None:
        self.audit.append(
            AuditEvent(
                event_id=uuid4(),
                investigation_id=investigation_id,
                actor=actor,
                actor_type=actor_type,
                event_type=event_type,
                timestamp=datetime.now(timezone.utc),
                evidence_ids=evidence_ids,
                details=details or {},
            )
        )


def build_agent_identity(role: AgentResponsibility) -> AgentIdentity:
    return AgentIdentity(
        role=role,
        responsibility=ROLE_DESCRIPTIONS[role],
        invocation_id=uuid4(),
    )


def build_execution_metadata(started_at: datetime, attempt_number: int = 1) -> ExecutionMetadata:
    completed_at = datetime.now(timezone.utc)
    if completed_at < started_at:
        completed_at = started_at
    duration = max(0.0, (completed_at - started_at).total_seconds())
    return ExecutionMetadata(
        started_at=started_at,
        completed_at=completed_at,
        attempt_number=attempt_number,
        duration_seconds=duration,
    )


def error_from_exception(exc: Exception, *, component: str) -> AgentError:
    err = getattr(exc, "error", None)
    if err is not None:
        return AgentError(
            stable_code=err.code,
            message=err.message,
            retryable=err.retryable,
            component=component,
            details=err.details,
        )
    return AgentError(
        stable_code="AGENT.EXECUTION_FAILED",
        message=str(exc) or exc.__class__.__name__,
        retryable=False,
        component=component,
    )


def compare_aoi_with_boundary(
    aoi: AreaOfInterest,
    boundary: AreaOfInterest | None,
) -> BoundaryRelation:
    """Deterministically compare investigation AOI bounding extent against documented boundary."""
    if boundary is None:
        return BoundaryRelation.NO_BOUNDARY_DOCUMENTED
    if aoi.coordinate_reference_system != boundary.coordinate_reference_system:
        return BoundaryRelation.BOUNDARY_UNVERIFIED
    aoi_box = _aoi_bbox(aoi)
    bnd_box = _aoi_bbox(boundary)
    if aoi_box is None or bnd_box is None:
        return BoundaryRelation.BOUNDARY_UNVERIFIED
    ax0, ay0, ax1, ay1 = aoi_box
    bx0, by0, bx1, by1 = bnd_box
    if ax0 >= bx0 and ay0 >= by0 and ax1 <= bx1 and ay1 <= by1:
        return BoundaryRelation.INSIDE_DOCUMENTED_BOUNDARY
    if ax1 <= bx0 or ax0 >= bx1 or ay1 <= by0 or ay0 >= by1:
        return BoundaryRelation.OUTSIDE_DOCUMENTED_BOUNDARY
    return BoundaryRelation.PARTIALLY_OUTSIDE_DOCUMENTED_BOUNDARY


def _aoi_bbox(aoi: AreaOfInterest) -> tuple[float, float, float, float] | None:
    if aoi.geometry_type == "Point":
        x, y = float(aoi.coordinates[0]), float(aoi.coordinates[1])
        return (x, y, x, y)
    if aoi.geometry_type == "BoundingBox":
        return tuple(float(v) for v in aoi.coordinates[:4])  # type: ignore[return-value]
    if aoi.geometry_type == "Polygon":
        xs = [float(v) for v in aoi.coordinates[::2]]
        ys = [float(v) for v in aoi.coordinates[1::2]]
        return (min(xs), min(ys), max(xs), max(ys))
    return None
