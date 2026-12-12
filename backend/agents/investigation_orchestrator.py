"""Agent 1 — Investigation Orchestrator service."""

from datetime import datetime, timezone
import json
from uuid import UUID, uuid4

from satellite.remote_workload import (
    RemoteWorkloadExecutionError,
    SandcoveryRemoteWorkloadService,
)
from services.reliability_supervisor import OperationContext
from services.wellknown import (
    DEFAULT_INVESTIGATION_CAPABILITY_NEEDS,
    WellknownDiscoveryService,
)
from shared.contracts import (
    AgentResponsibility,
    AuditActorType,
    InvestigationStatus,
    InvestigationTransitionRequest,
    InvestigationWorkflowRequest,
    InvestigationWorkflowResult,
    SandcoveryRemoteExecutionRequest,
    SandcoveryWorkloadExecutionReport,
    WellknownDiscoveryResult,
    WellknownRequirementQuery,
)

from .base import AgentExecutionContext
from .graph import build_investigation_graph


class InvestigationOrchestrator:
    """Coordinates the LangGraph workflow, checkpoints, cancellation, and idempotency."""

    def __init__(self, context: AgentExecutionContext) -> None:
        self._context = context
        self._graph = build_investigation_graph(context)

    def run(self, request: InvestigationWorkflowRequest) -> InvestigationWorkflowResult:
        if request.idempotency_key:
            op_ctx = OperationContext(
                operation_name="investigation_workflow.run",
                component=AgentResponsibility.INVESTIGATION_ORCHESTRATOR.value,
                investigation_id=request.investigation_id,
                consequential=True,
                idempotency_key=request.idempotency_key,
            )
            payload = self._context.reliability.execute_idempotent(
                op_ctx,
                request.model_dump(mode="json"),
                lambda: self._execute_graph(request).model_dump(mode="json"),
            )
            return InvestigationWorkflowResult.model_validate(payload)
        return self._execute_graph(request)

    def discover_external_capabilities(
        self,
        investigation_id: UUID,
        queries: tuple[WellknownRequirementQuery, ...] = DEFAULT_INVESTIGATION_CAPABILITY_NEEDS,
        *,
        verify_top_status: bool = True,
    ) -> WellknownDiscoveryResult:
        """Use Wellknown to discover and verify external capabilities without executing them."""
        self._context.authorize_tool(
            role=AgentResponsibility.INVESTIGATION_ORCHESTRATOR,
            tool_name="wellknown.resolve",
            investigation_id=investigation_id,
        )
        service = self._context.wellknown_service or WellknownDiscoveryService(
            ledger=self._context.ledger,
            audit=self._context.audit,
            security=self._context.security,
            reliability=self._context.reliability,
        )
        return service.discover_investigation_capabilities(
            investigation_id,
            queries=queries,
            verify_top_status=verify_top_status,
        )

    def execute_remote_manifest_workload(
        self,
        request: SandcoveryRemoteExecutionRequest,
        *,
        require_human_approval: bool = True,
    ) -> SandcoveryWorkloadExecutionReport:
        """Execute an approved, bounded Sandcovery manifest workload and compare with local."""
        self._context.authorize_tool(
            role=AgentResponsibility.INVESTIGATION_ORCHESTRATOR,
            tool_name="sandcovery.execute_workload",
            investigation_id=request.investigation_id,
        )
        snap = self._context.state.get(request.investigation_id)
        if self._context.is_cancelled(request.investigation_id) or snap.investigation.status in {
            InvestigationStatus.CANCELLED,
            InvestigationStatus.COMPLETED,
            InvestigationStatus.FAILED,
        }:
            raise RemoteWorkloadExecutionError(
                "SANDCOVERY.TERMINAL_OR_CANCELLED",
                f"Cannot execute remote workload on {snap.investigation.status.value} investigation.",
                investigation_id=request.investigation_id,
            )
        service = self._context.sandcovery_service or SandcoveryRemoteWorkloadService(
            ledger=self._context.ledger,
            audit=self._context.audit,
            approvals=self._context.approvals,
            security=self._context.security,
            reliability=self._context.reliability,
        )
        return service.execute_and_compare(
            request,
            require_human_approval=require_human_approval,
        )

    def _execute_graph(
        self,
        request: InvestigationWorkflowRequest,
    ) -> InvestigationWorkflowResult:
        wellknown_result: WellknownDiscoveryResult | None = None
        if request.discover_external_capabilities and not self._context.is_cancelled(
            request.investigation_id
        ):
            snap = self._context.state.get(request.investigation_id)
            if snap.investigation.status not in {
                InvestigationStatus.COMPLETED,
                InvestigationStatus.FAILED,
                InvestigationStatus.CANCELLED,
            }:
                queries = (
                    request.capability_needs
                    if request.capability_needs
                    else DEFAULT_INVESTIGATION_CAPABILITY_NEEDS
                )
                wellknown_result = self.discover_external_capabilities(
                    request.investigation_id,
                    queries=queries,
                )

        run_id = uuid4()
        initial_state = {
            "run_id": str(run_id),
            "investigation_id": str(request.investigation_id),
            "request": request,
            "plan": [],
            "completed_nodes": [],
            "failed_nodes": [],
            "evidence_ids": [],
            "errors": [],
            "agent_outputs": {},
            "correction_iteration": 0,
            "cancelled": False,
            "blocked_or_failed": False,
        }
        final = self._graph.invoke(initial_state)
        sat = final.get("satellite_output")
        chg = final.get("change_output")
        alt = final.get("alternatives_output")
        jur = final.get("jurisdiction_output")
        rec = final.get("records_output")
        pub = final.get("public_records_output")
        rep = final.get("report_output")
        aud = final.get("audit_output")
        snapshot = self._context.state.get(request.investigation_id)
        completed_nodes = tuple(dict.fromkeys(final.get("completed_nodes", [])))
        failed_nodes = tuple(dict.fromkeys(final.get("failed_nodes", [])))
        evidence_ids = tuple(
            dict.fromkeys(
                [
                    *final.get("evidence_ids", []),
                    *(wellknown_result.evidence_ids if wellknown_result else ()),
                    *(wellknown_result.missing_evidence_ids if wellknown_result else ()),
                ]
            )
        )
        partial_success = bool(completed_nodes and failed_nodes)

        return InvestigationWorkflowResult(
            run_id=run_id,
            investigation_id=request.investigation_id,
            final_state=final.get("final_state", snapshot.investigation.status),
            plan=tuple(final.get("plan", [])),
            completed_nodes=completed_nodes,
            failed_nodes=failed_nodes,
            partial_success=partial_success,
            cancelled=bool(final.get("cancelled", False)),
            correction_iterations=final.get("correction_iteration", 0),
            evidence_ids=evidence_ids,
            agent_outputs=final.get("agent_outputs", {}),
            satellite_analysis=chg.analysis if chg else None,
            hypotheses=alt.hypotheses if alt else (),
            jurisdiction=jur.profile if jur else None,
            documents=rec.documents if rec else (),
            public_record_drafts=pub.drafts if pub else (),
            objections=aud.objections if aud else (),
            validation_report=final.get("validation_report"),
            report=rep.report if rep else None,
            wellknown_discovery=wellknown_result,
            errors=tuple(final.get("errors", [])),
        )

    def cancel(
        self,
        investigation_id: UUID,
        *,
        actor: str,
        reason: str,
    ) -> InvestigationStatus:
        snap = self._context.state.get(investigation_id)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._context.database.transaction() as connection:
            existing = connection.execute(
                "SELECT run_id, state_json FROM workflow_checkpoints WHERE investigation_id = ?",
                (str(investigation_id),),
            ).fetchone()
            run_id = existing["run_id"] if existing else str(uuid4())
            state_json = existing["state_json"] if existing else "{}"
            connection.execute(
                """
                INSERT INTO workflow_checkpoints (
                    investigation_id, run_id, status, cancelled, cancellation_reason,
                    state_json, updated_at
                ) VALUES (?, ?, 'CANCELLED', 1, ?, ?, ?)
                ON CONFLICT(investigation_id) DO UPDATE SET
                    status = 'CANCELLED',
                    cancelled = 1,
                    cancellation_reason = excluded.cancellation_reason,
                    updated_at = excluded.updated_at
                """,
                (str(investigation_id), run_id, reason, state_json, now_iso),
            )
        snap = self._context.state.get(investigation_id)
        if snap.investigation.status not in {
            InvestigationStatus.COMPLETED,
            InvestigationStatus.FAILED,
            InvestigationStatus.CANCELLED,
        }:
            updated = self._context.state.transition(
                InvestigationTransitionRequest(
                    investigation_id=investigation_id,
                    expected_state=snap.investigation.status,
                    expected_version=snap.version,
                    next_state=InvestigationStatus.CANCELLED,
                    actor=actor,
                    actor_type=AuditActorType.HUMAN,
                    reason=reason,
                )
            )
            return updated.investigation.status
        return snap.investigation.status

    def get_checkpoint(self, investigation_id: UUID) -> dict[str, object] | None:
        with self._context.database.transaction(write=False) as connection:
            row = connection.execute(
                "SELECT run_id, status, cancelled, cancellation_reason, state_json, updated_at "
                "FROM workflow_checkpoints WHERE investigation_id = ?",
                (str(investigation_id),),
            ).fetchone()
        if row is None:
            return None
        return {
            "investigation_id": str(investigation_id),
            "run_id": row["run_id"],
            "status": row["status"],
            "cancelled": bool(row["cancelled"]),
            "cancellation_reason": row["cancellation_reason"],
            "state": json.loads(row["state_json"]),
            "updated_at": row["updated_at"],
        }
