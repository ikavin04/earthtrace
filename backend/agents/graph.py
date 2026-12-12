"""LangGraph orchestration graph coordinating all nine specialist responsibilities."""

from datetime import datetime, timezone
import json
import operator
from typing import Annotated, Any, TypedDict
from uuid import UUID, uuid4

from langgraph.graph import END, START, StateGraph

from satellite.aoi import validate_aoi
from shared.contracts import (
    AgentError,
    AgentOutputEnvelope,
    AgentResponsibility,
    AlternativeExplanationInput,
    AlternativeExplanationOutput,
    AuditActorType,
    AuditEventType,
    ChangeDetectionInput,
    ChangeDetectionOutput,
    ClaimType,
    EnvironmentalRecordsInput,
    EnvironmentalRecordsOutput,
    InvestigationPlanStep,
    InvestigationStatus,
    InvestigationTransitionRequest,
    InvestigationWorkflowRequest,
    InvestigationWorkflowResult,
    JurisdictionInput,
    JurisdictionOutput,
    MaterialClaim,
    ObjectionResolutionStatus,
    PublicRecordsPrepInput,
    PublicRecordsPrepOutput,
    ReportBuildInput,
    ReportBuildOutput,
    SatelliteIntelligenceInput,
    SatelliteIntelligenceOutput,
    SkepticalAuditInput,
    SkepticalAuditOutput,
    ValidationRequest,
    ValidationReport,
    ValidationStatus,
)

from .base import (
    AgentExecutionContext,
    build_agent_identity,
    build_execution_metadata,
    error_from_exception,
)
from .change_detection import run_change_detection
from .environmental_alternatives import run_environmental_alternatives
from .environmental_records import run_environmental_records
from .investigation_report_planner import run_investigation_report_planner
from .jurisdiction_intelligence import run_jurisdiction_intelligence
from .public_records_preparation import run_public_records_preparation
from .satellite_intelligence import run_satellite_intelligence
from .skeptical_evidence_auditor import run_skeptical_evidence_auditor


def _merge_dicts(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    merged = dict(left)
    merged.update(right)
    return merged


class InvestigationGraphState(TypedDict, total=False):
    run_id: str
    investigation_id: str
    request: InvestigationWorkflowRequest
    plan: list[InvestigationPlanStep]
    completed_nodes: Annotated[list[str], operator.add]
    failed_nodes: Annotated[list[str], operator.add]
    evidence_ids: Annotated[list[UUID], operator.add]
    errors: Annotated[list[AgentError], operator.add]
    agent_outputs: Annotated[dict[str, AgentOutputEnvelope], _merge_dicts]
    satellite_output: SatelliteIntelligenceOutput | None
    change_output: ChangeDetectionOutput | None
    jurisdiction_output: JurisdictionOutput | None
    records_output: EnvironmentalRecordsOutput | None
    alternatives_output: AlternativeExplanationOutput | None
    public_records_output: PublicRecordsPrepOutput | None
    validation_report: ValidationReport | None
    audit_output: SkepticalAuditOutput | None
    report_output: ReportBuildOutput | None
    correction_iteration: int
    cancelled: bool
    blocked_or_failed: bool
    final_state: InvestigationStatus


def build_investigation_graph(context: AgentExecutionContext):
    """Compile a dependency-aware LangGraph StateGraph for all nine roles."""

    def _checkpoint(state: InvestigationGraphState, status_value: str) -> None:
        investigation_id = state["investigation_id"]
        run_id = state["run_id"]
        snapshot = {
            "completed_nodes": state.get("completed_nodes", []),
            "failed_nodes": state.get("failed_nodes", []),
            "correction_iteration": state.get("correction_iteration", 0),
            "evidence_count": len(state.get("evidence_ids", [])),
        }
        now_iso = datetime.now(timezone.utc).isoformat()
        with context.database.transaction() as connection:
            existing = connection.execute(
                "SELECT cancelled, cancellation_reason FROM workflow_checkpoints "
                "WHERE investigation_id = ?",
                (investigation_id,),
            ).fetchone()
            cancelled = int(existing["cancelled"]) if existing else 0
            reason = existing["cancellation_reason"] if existing else None
            connection.execute(
                """
                INSERT INTO workflow_checkpoints (
                    investigation_id, run_id, status, cancelled, cancellation_reason,
                    state_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(investigation_id) DO UPDATE SET
                    run_id = excluded.run_id,
                    status = excluded.status,
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (
                    investigation_id,
                    run_id,
                    status_value,
                    cancelled,
                    reason,
                    json.dumps(snapshot),
                    now_iso,
                ),
            )

    def _transition_to(
        investigation_id: UUID,
        next_state: InvestigationStatus,
        reason: str,
    ) -> InvestigationStatus:
        snap = context.state.get(investigation_id)
        if snap.investigation.status == next_state:
            return next_state
        if snap.investigation.status in {
            InvestigationStatus.COMPLETED,
            InvestigationStatus.FAILED,
            InvestigationStatus.CANCELLED,
        }:
            return snap.investigation.status
        updated = context.state.transition(
            InvestigationTransitionRequest(
                investigation_id=investigation_id,
                expected_state=snap.investigation.status,
                expected_version=snap.version,
                next_state=next_state,
                actor=AgentResponsibility.INVESTIGATION_ORCHESTRATOR.value,
                actor_type=AuditActorType.SERVICE,
                reason=reason,
            )
        )
        return updated.investigation.status

    def plan_node(state: InvestigationGraphState) -> dict[str, Any]:
        started_at = datetime.now(timezone.utc)
        req = state["request"]
        investigation_id = req.investigation_id
        identity = build_agent_identity(AgentResponsibility.INVESTIGATION_ORCHESTRATOR)

        if context.is_cancelled(investigation_id):
            _transition_to(
                investigation_id,
                InvestigationStatus.CANCELLED,
                "Investigation was cancelled before planning.",
            )
            return {
                "cancelled": True,
                "blocked_or_failed": True,
                "final_state": InvestigationStatus.CANCELLED,
            }

        snap = context.state.get(investigation_id)
        if snap.investigation.status in {
            InvestigationStatus.COMPLETED,
            InvestigationStatus.FAILED,
        }:
            return {
                "blocked_or_failed": True,
                "final_state": snap.investigation.status,
            }

        try:
            context.authorize_tool(
                role=AgentResponsibility.INVESTIGATION_ORCHESTRATOR,
                tool_name="workflow.plan",
                investigation_id=investigation_id,
            )
            context.security.validate_request_size(
                req.model_dump(mode="json"),
                investigation_id=investigation_id,
            )
            context.security.assert_no_secrets(
                req.model_dump(mode="json"),
                investigation_id=investigation_id,
            )
            validate_aoi(
                req.satellite_request.area_of_interest,
                maximum_area_km2=req.satellite_request.maximum_aoi_area_km2,
                investigation_id=investigation_id,
            )

            plan = [
                InvestigationPlanStep(
                    step_name="satellite_intelligence",
                    role=AgentResponsibility.SATELLITE_INTELLIGENCE,
                    depends_on=("plan",),
                    parallel_group="discovery",
                ),
                InvestigationPlanStep(
                    step_name="jurisdiction_intelligence",
                    role=AgentResponsibility.JURISDICTION_INTELLIGENCE,
                    depends_on=("plan",),
                    parallel_group="discovery",
                ),
                InvestigationPlanStep(
                    step_name="change_detection",
                    role=AgentResponsibility.CHANGE_DETECTION,
                    depends_on=("satellite_intelligence",),
                    parallel_group="analysis",
                ),
                InvestigationPlanStep(
                    step_name="environmental_records",
                    role=AgentResponsibility.ENVIRONMENTAL_RECORDS,
                    depends_on=("jurisdiction_intelligence",),
                    parallel_group="analysis",
                ),
                InvestigationPlanStep(
                    step_name="environmental_alternatives",
                    role=AgentResponsibility.ENVIRONMENTAL_ALTERNATIVE_EXPLANATION,
                    depends_on=("change_detection", "environmental_records"),
                ),
                InvestigationPlanStep(
                    step_name="public_records_preparation",
                    role=AgentResponsibility.PUBLIC_RECORDS_PREPARATION,
                    depends_on=("environmental_alternatives",),
                ),
                InvestigationPlanStep(
                    step_name="verify_and_audit",
                    role=AgentResponsibility.SKEPTICAL_EVIDENCE_AUDITOR,
                    depends_on=("public_records_preparation",),
                ),
                InvestigationPlanStep(
                    step_name="report_planner",
                    role=AgentResponsibility.INVESTIGATION_REPORT_AND_ACTION_PLANNER,
                    depends_on=("verify_and_audit",),
                ),
            ]

            context.authorize_tool(
                role=AgentResponsibility.INVESTIGATION_ORCHESTRATOR,
                tool_name="state.transition_validated",
                investigation_id=investigation_id,
            )
            _transition_to(
                investigation_id,
                InvestigationStatus.PLANNED,
                "Investigation request and AOI validated; execution plan created.",
            )

            if req.require_human_approval_for_action:
                _transition_to(
                    investigation_id,
                    InvestigationStatus.AWAITING_APPROVAL,
                    "Workflow action requires backend-verified human approval before execution.",
                )
                if req.approved_action is None or req.action_approval_id is None:
                    raise PermissionError("Action approval is missing or not registered.")
                if req.approved_action.investigation_id != investigation_id:
                    raise PermissionError(
                        "Approved action belongs to a different investigation."
                    )
                context.approvals.inspect_approval(
                    action=req.approved_action,
                    approval_id=req.action_approval_id,
                )

            _transition_to(
                investigation_id,
                InvestigationStatus.EXECUTING,
                "Executing parallel discovery and specialist analysis workflow.",
            )
            envelope = AgentOutputEnvelope(
                investigation_id=investigation_id,
                agent=identity,
                execution=build_execution_metadata(started_at),
            )
            _checkpoint(state, InvestigationStatus.EXECUTING.value)
            return {
                "plan": plan,
                "completed_nodes": ["plan"],
                "agent_outputs": {"plan": envelope},
                "correction_iteration": 0,
                "cancelled": False,
                "blocked_or_failed": False,
            }
        except Exception as exc:
            err = error_from_exception(
                exc, component=AgentResponsibility.INVESTIGATION_ORCHESTRATOR.value
            )
            snap = context.state.get(investigation_id)
            if snap.investigation.status == InvestigationStatus.AWAITING_APPROVAL:
                final_status = InvestigationStatus.AWAITING_APPROVAL
            else:
                final_status = _transition_to(
                    investigation_id,
                    InvestigationStatus.FAILED,
                    f"Orchestrator planning or approval gate failed: {err.stable_code}",
                )
            envelope = AgentOutputEnvelope(
                investigation_id=investigation_id,
                agent=identity,
                errors=(err,),
                execution=build_execution_metadata(started_at),
            )
            return {
                "failed_nodes": ["plan"],
                "errors": [err],
                "agent_outputs": {"plan": envelope},
                "blocked_or_failed": True,
                "final_state": final_status,
            }

    def satellite_node(state: InvestigationGraphState) -> dict[str, Any]:
        req = state["request"]
        if state.get("cancelled") or context.is_cancelled(req.investigation_id):
            return {"cancelled": True}
        out = run_satellite_intelligence(
            SatelliteIntelligenceInput(
                search_request=req.satellite_request,
                run_id=UUID(state["run_id"]),
                data_designation=req.data_designation,
            ),
            context,
        )
        failed = bool(out.envelope.errors)
        return {
            "satellite_output": out,
            "completed_nodes": [] if failed else ["satellite_intelligence"],
            "failed_nodes": ["satellite_intelligence"] if failed else [],
            "evidence_ids": list(out.observation_evidence_ids) + list(out.missing_evidence_ids),
            "errors": list(out.envelope.errors),
            "agent_outputs": {"satellite_intelligence": out.envelope},
        }

    def jurisdiction_node(state: InvestigationGraphState) -> dict[str, Any]:
        req = state["request"]
        if state.get("cancelled") or context.is_cancelled(req.investigation_id):
            return {"cancelled": True}
        out = run_jurisdiction_intelligence(
            JurisdictionInput(
                investigation_id=req.investigation_id,
                area_of_interest=req.satellite_request.area_of_interest,
                requested_at=datetime.now(timezone.utc),
            ),
            context,
        )
        failed = bool(out.envelope.errors)
        return {
            "jurisdiction_output": out,
            "completed_nodes": [] if failed else ["jurisdiction_intelligence"],
            "failed_nodes": ["jurisdiction_intelligence"] if failed else [],
            "evidence_ids": list(out.evidence_ids) + list(out.missing_evidence_ids),
            "errors": list(out.envelope.errors),
            "agent_outputs": {"jurisdiction_intelligence": out.envelope},
        }

    def change_detection_node(state: InvestigationGraphState) -> dict[str, Any]:
        req = state["request"]
        if state.get("cancelled") or context.is_cancelled(req.investigation_id):
            return {"cancelled": True}
        iteration = state.get("correction_iteration", 0)
        if iteration > 0:
            audit_out = state.get("audit_output")
            roles = set(audit_out.routed_correction_roles) if audit_out else set()
            if AgentResponsibility.CHANGE_DETECTION not in roles:
                return {}
        sat = state.get("satellite_output")
        if sat is None or sat.selected_pair is None or not sat.retrieved_assets:
            return {
                "change_output": None,
                "failed_nodes": ["change_detection"],
            }
        suffix = f"_iter{iteration}" if iteration > 0 else ""
        out_path = context.data_directory / state["run_id"] / f"changed_pixels{suffix}.tif"
        out = run_change_detection(
            ChangeDetectionInput(
                investigation_id=req.investigation_id,
                search_request=req.satellite_request,
                pair=sat.selected_pair,
                retrieved_assets=sat.retrieved_assets,
                observation_evidence_ids=sat.observation_evidence_ids,
                output_path=str(out_path),
                run_id=UUID(state["run_id"]),
                data_designation=req.data_designation,
            ),
            context,
        )
        failed = bool(out.envelope.errors)
        return {
            "change_output": out,
            "completed_nodes": [] if failed else ["change_detection"],
            "failed_nodes": ["change_detection"] if failed else [],
            "evidence_ids": (
                [out.calculation_evidence_id] if out.calculation_evidence_id else []
            ),
            "errors": list(out.envelope.errors),
            "agent_outputs": {"change_detection": out.envelope},
        }

    def environmental_records_node(state: InvestigationGraphState) -> dict[str, Any]:
        req = state["request"]
        if state.get("cancelled") or context.is_cancelled(req.investigation_id):
            return {"cancelled": True}
        iteration = state.get("correction_iteration", 0)
        if iteration > 0:
            audit_out = state.get("audit_output")
            roles = set(audit_out.routed_correction_roles) if audit_out else set()
            if AgentResponsibility.ENVIRONMENTAL_RECORDS not in roles:
                return {}
        jur = state.get("jurisdiction_output")
        if jur is None:
            return {"records_output": None, "failed_nodes": ["environmental_records"]}
        out = run_environmental_records(
            EnvironmentalRecordsInput(
                investigation_id=req.investigation_id,
                area_of_interest=req.satellite_request.area_of_interest,
                jurisdiction=jur.profile,
                start_date=req.satellite_request.start_date,
                end_date=req.satellite_request.end_date,
            ),
            context,
        )
        failed = bool(out.envelope.errors)
        return {
            "records_output": out,
            "completed_nodes": [] if failed else ["environmental_records"],
            "failed_nodes": ["environmental_records"] if failed else [],
            "evidence_ids": (
                list(out.document_evidence_ids)
                + list(out.missing_evidence_ids)
                + list(out.conflict_evidence_ids)
            ),
            "errors": list(out.envelope.errors),
            "agent_outputs": {"environmental_records": out.envelope},
        }

    def alternatives_node(state: InvestigationGraphState) -> dict[str, Any]:
        req = state["request"]
        if state.get("cancelled") or context.is_cancelled(req.investigation_id):
            return {"cancelled": True}
        sat = state.get("satellite_output")
        chg = state.get("change_output")
        out = run_environmental_alternatives(
            AlternativeExplanationInput(
                investigation_id=req.investigation_id,
                area_of_interest=req.satellite_request.area_of_interest,
                calculation_evidence_id=chg.calculation_evidence_id if chg else None,
                analysis=chg.analysis if chg else None,
                observation_evidence_ids=sat.observation_evidence_ids if sat else (),
                context_signals=req.context_signals,
            ),
            context,
        )
        failed = bool(out.envelope.errors)
        return {
            "alternatives_output": out,
            "completed_nodes": [] if failed else ["environmental_alternatives"],
            "failed_nodes": ["environmental_alternatives"] if failed else [],
            "evidence_ids": list(out.hypothesis_evidence_ids) + list(out.missing_evidence_ids),
            "errors": list(out.envelope.errors),
            "agent_outputs": {"environmental_alternatives": out.envelope},
        }

    def public_records_node(state: InvestigationGraphState) -> dict[str, Any]:
        req = state["request"]
        if state.get("cancelled") or context.is_cancelled(req.investigation_id):
            return {"cancelled": True}
        jur = state.get("jurisdiction_output")
        rec = state.get("records_output")
        sat = state.get("satellite_output")
        alt = state.get("alternatives_output")
        missing_ids: list[UUID] = []
        descriptions: list[str] = []
        if rec and rec.missing_evidence_ids:
            missing_ids.extend(rec.missing_evidence_ids)
            descriptions.append("Official environmental permits, approvals, and project boundaries")
        if jur and jur.missing_evidence_ids:
            missing_ids.extend(jur.missing_evidence_ids)
            descriptions.append("Authoritative administrative jurisdiction and agency designation")
        if sat and sat.missing_evidence_ids:
            missing_ids.extend(sat.missing_evidence_ids)
        if alt and alt.missing_evidence_ids:
            missing_ids.extend(alt.missing_evidence_ids)
        missing_tuple = tuple(dict.fromkeys(missing_ids))
        if jur is None:
            return {"failed_nodes": ["public_records_preparation"]}
        out = run_public_records_preparation(
            PublicRecordsPrepInput(
                investigation_id=req.investigation_id,
                jurisdiction=jur.profile,
                missing_evidence_ids=missing_tuple,
                missing_descriptions=tuple(descriptions),
            ),
            context,
        )
        failed = bool(out.envelope.errors)
        return {
            "public_records_output": out,
            "completed_nodes": [] if failed else ["public_records_preparation"],
            "failed_nodes": ["public_records_preparation"] if failed else [],
            "evidence_ids": list(out.evidence_ids),
            "errors": list(out.envelope.errors),
            "agent_outputs": {"public_records_preparation": out.envelope},
        }

    def verify_and_audit_node(state: InvestigationGraphState) -> dict[str, Any]:
        req = state["request"]
        investigation_id = req.investigation_id
        if state.get("cancelled") or context.is_cancelled(investigation_id):
            _transition_to(
                investigation_id,
                InvestigationStatus.CANCELLED,
                "Investigation cancelled prior to verification and audit.",
            )
            return {
                "cancelled": True,
                "final_state": InvestigationStatus.CANCELLED,
            }
        _transition_to(
            investigation_id,
            InvestigationStatus.VERIFYING,
            "Running deterministic EvidencePolicyValidator before skeptical audit.",
        )
        original_records = context.ledger.list_for_investigation(investigation_id, limit=1000)
        chg = state.get("change_output")
        analysis = chg.analysis if chg else None
        claims = list(req.proposed_claims)
        if not claims:
            if chg and chg.calculation_evidence_id is not None and analysis is not None:
                claims.append(
                    MaterialClaim(
                        investigation_id=investigation_id,
                        statement=(
                            f"Potential spectral change calculated ({analysis.potentially_changed_pixels} "
                            f"of {analysis.valid_pixels} valid pixels)."
                        ),
                        claim_type=ClaimType.CALCULATION,
                        evidence_ids=(chg.calculation_evidence_id,),
                        material=True,
                    )
                )
            elif original_records:
                claims.append(
                    MaterialClaim(
                        investigation_id=investigation_id,
                        statement="Recorded evidentiary state for investigation.",
                        claim_type=(
                            ClaimType.MISSING_RECORD
                            if original_records[0].evidence_type.value == "MISSING"
                            else ClaimType.OBSERVATION
                        ),
                        evidence_ids=(original_records[0].evidence_id,),
                        material=True,
                    )
                )
            else:
                claims.append(
                    MaterialClaim(
                        investigation_id=investigation_id,
                        statement="No evidence records available.",
                        claim_type=ClaimType.GENERAL,
                        material=False,
                    )
                )

        workloads = (
            (chg.workload_provenance,)
            if chg and chg.workload_provenance is not None
            else ()
        )
        validation_report = context.validator.validate_and_record(
            ValidationRequest(
                investigation_id=investigation_id,
                claims=tuple(claims),
                workloads=workloads,
                area_of_interest=req.satellite_request.area_of_interest,
            )
        )

        _transition_to(
            investigation_id,
            InvestigationStatus.AUDITING,
            "Running independent Skeptical Evidence Auditor over raw ledger records.",
        )
        prior_obj = state.get("audit_output").objections if state.get("audit_output") else ()
        audit_out = run_skeptical_evidence_auditor(
            SkepticalAuditInput(
                investigation_id=investigation_id,
                original_evidence_records=original_records,
                claims=tuple(claims),
                satellite_analysis=analysis,
                processing_parameters=(analysis.processing_parameters if analysis else {}),
                known_limitations=(analysis.limitations if analysis else ()),
                prior_objections=prior_obj,
                correction_iteration=state.get("correction_iteration", 0),
            ),
            context,
            max_correction_iterations=req.correction_max_iterations,
        )
        _checkpoint(state, InvestigationStatus.AUDITING.value)
        return {
            "validation_report": validation_report,
            "audit_output": audit_out,
            "completed_nodes": ["verify_and_audit"],
            "evidence_ids": (
                ([validation_report.validation_evidence_id] if validation_report.validation_evidence_id else [])
                + list(audit_out.evidence_ids)
            ),
            "agent_outputs": {"skeptical_evidence_auditor": audit_out.envelope},
        }

    def correction_router_node(state: InvestigationGraphState) -> dict[str, Any]:
        req = state["request"]
        investigation_id = req.investigation_id
        next_iter = state.get("correction_iteration", 0) + 1
        _transition_to(
            investigation_id,
            InvestigationStatus.NEEDS_MORE_EVIDENCE,
            f"Auditor requested correction (iteration {next_iter}); routing to responsible role.",
        )
        _transition_to(
            investigation_id,
            InvestigationStatus.PLANNED,
            f"Re-planning bounded correction iteration {next_iter}.",
        )
        _transition_to(
            investigation_id,
            InvestigationStatus.EXECUTING,
            f"Executing bounded correction iteration {next_iter}.",
        )
        context.record_audit(
            investigation_id=investigation_id,
            actor=AgentResponsibility.INVESTIGATION_ORCHESTRATOR.value,
            actor_type=AuditActorType.SERVICE,
            event_type=AuditEventType.CORRECTION,
            details={"correction_iteration": next_iter},
        )
        return {
            "correction_iteration": next_iter,
            "completed_nodes": [f"correction_iteration_{next_iter}"],
        }

    def report_planner_node(state: InvestigationGraphState) -> dict[str, Any]:
        req = state["request"]
        investigation_id = req.investigation_id
        if state.get("cancelled") or context.is_cancelled(investigation_id):
            _transition_to(
                investigation_id,
                InvestigationStatus.CANCELLED,
                "Investigation cancelled before report generation.",
            )
            return {"cancelled": True, "final_state": InvestigationStatus.CANCELLED}

        snap = context.state.get(investigation_id)
        original_records = context.ledger.list_for_investigation(investigation_id, limit=1000)
        chg = state.get("change_output")
        jur = state.get("jurisdiction_output")
        report_out = run_investigation_report_planner(
            ReportBuildInput(
                investigation=snap.investigation,
                original_evidence_records=original_records,
                satellite_analysis=chg.analysis if chg else None,
                alternatives=state.get("alternatives_output"),
                jurisdiction=jur.profile if jur else None,
                records=state.get("records_output"),
                public_record_drafts=state.get("public_records_output"),
                audit_output=state.get("audit_output"),
                validation_report=state.get("validation_report"),
            ),
            context,
        )
        final_status = _transition_to(
            investigation_id,
            InvestigationStatus.AWAITING_HUMAN_REVIEW,
            "Report drafted; awaiting authenticated human review before any completion.",
        )
        _checkpoint(state, final_status.value)
        return {
            "report_output": report_out,
            "completed_nodes": ["report_planner"],
            "evidence_ids": (
                [report_out.report.report_evidence_id]
                if report_out.report.report_evidence_id
                else []
            ),
            "agent_outputs": {"investigation_report_and_action_planner": report_out.envelope},
            "final_state": final_status,
        }

    def cancelled_node(state: InvestigationGraphState) -> dict[str, Any]:
        investigation_id = state["request"].investigation_id
        final_status = _transition_to(
            investigation_id,
            InvestigationStatus.CANCELLED,
            "Investigation execution stopped due to cancellation.",
        )
        return {"cancelled": True, "final_state": final_status}

    def route_after_plan(state: InvestigationGraphState) -> list[str] | str:
        if state.get("cancelled"):
            return "cancelled"
        if state.get("blocked_or_failed"):
            return END
        return ["satellite_intelligence", "jurisdiction_intelligence"]

    def route_after_audit(state: InvestigationGraphState) -> str:
        if state.get("cancelled"):
            return "cancelled"
        audit_out = state.get("audit_output")
        req = state["request"]
        if (
            audit_out is not None
            and audit_out.audit_outcome == ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE
            and state.get("correction_iteration", 0) < req.correction_max_iterations
        ):
            return "correction_router"
        return "report_planner"

    def route_after_correction(state: InvestigationGraphState) -> list[str] | str:
        audit_out = state.get("audit_output")
        if audit_out is not None:
            roles = set(audit_out.routed_correction_roles)
            if (
                AgentResponsibility.CHANGE_DETECTION in roles
                or AgentResponsibility.ENVIRONMENTAL_RECORDS in roles
            ):
                return ["change_detection", "environmental_records"]
        return "environmental_alternatives"

    builder = StateGraph(InvestigationGraphState)
    builder.add_node("plan", plan_node)
    builder.add_node("satellite_intelligence", satellite_node)
    builder.add_node("jurisdiction_intelligence", jurisdiction_node)
    builder.add_node("change_detection", change_detection_node)
    builder.add_node("environmental_records", environmental_records_node)
    builder.add_node("environmental_alternatives", alternatives_node)
    builder.add_node("public_records_preparation", public_records_node)
    builder.add_node("verify_and_audit", verify_and_audit_node)
    builder.add_node("correction_router", correction_router_node)
    builder.add_node("report_planner", report_planner_node)
    builder.add_node("cancelled", cancelled_node)

    builder.add_edge(START, "plan")
    builder.add_conditional_edges(
        "plan",
        route_after_plan,
        ["satellite_intelligence", "jurisdiction_intelligence", "cancelled", END],
    )
    builder.add_edge("satellite_intelligence", "change_detection")
    builder.add_edge("jurisdiction_intelligence", "environmental_records")
    builder.add_edge(
        ["change_detection", "environmental_records"],
        "environmental_alternatives",
    )
    builder.add_edge("environmental_alternatives", "public_records_preparation")
    builder.add_edge("public_records_preparation", "verify_and_audit")
    builder.add_conditional_edges(
        "verify_and_audit",
        route_after_audit,
        {
            "correction_router": "correction_router",
            "report_planner": "report_planner",
            "cancelled": "cancelled",
        },
    )
    builder.add_conditional_edges(
        "correction_router",
        route_after_correction,
        ["change_detection", "environmental_records", "environmental_alternatives"],
    )
    builder.add_edge("report_planner", END)
    builder.add_edge("cancelled", END)

    return builder.compile()
