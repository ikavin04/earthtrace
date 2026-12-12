"""FastAPI application exposing typed, server-enforced EarthTrace endpoints."""

from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from agents.base import AgentExecutionContext
from agents.investigation_orchestrator import InvestigationOrchestrator
from evidence.ledger import EvidenceLedgerError
from satellite.remote_workload import RemoteWorkloadExecutionError
from services.approval import ApprovalServiceError
from services.foundation import EarthTraceFoundation
from services.human_review import HumanReviewError
from services.investigation_state import InvestigationStateError
from services.reliability_supervisor import ReliabilityError
from services.security_policy_supervisor import SecurityPolicyError
from services.wellknown import DEFAULT_INVESTIGATION_CAPABILITY_NEEDS, WellknownError
from shared.contracts import (
    AuditActorType,
    ClaimType,
    EvidenceType,
    HumanReviewDecision,
    InvestigationCreateInput,
    InvestigationMetadata,
    InvestigationStateSnapshot,
    InvestigationStatus,
    InvestigationTransitionRequest,
    InvestigationWorkflowRequest,
    InvestigationWorkflowResult,
    MaterialClaim,
    SandcoveryRemoteExecutionRequest,
    SatelliteSearchRequest,
    ValidationRequest,
)

from .schemas import (
    ApprovalContract,
    ApprovalSubmissionRequest,
    AuditListResponse,
    CancelInvestigationRequest,
    EvidenceListResponse,
    HumanReviewSubmissionRequest,
    HumanReviewSubmissionResponse,
    InvestigationProgressResponse,
    InvestigationRunAPIRequest,
    ReportResponse,
    SandcoveryExecuteAPIRequest,
    SandcoveryWorkloadExecutionReport,
    WellknownDiscoverAPIRequest,
    WellknownDiscoveryResult,
)


def create_app(
    foundation: EarthTraceFoundation,
    *,
    orchestrator: InvestigationOrchestrator | None = None,
    data_directory: str | Path | None = None,
) -> FastAPI:
    """Create a FastAPI app wired to deterministic backend services."""
    resolved_dir = Path(
        data_directory or Path(__file__).resolve().parents[1] / "data" / "satellite"
    ).resolve()
    active_orchestrator = orchestrator or InvestigationOrchestrator(
        AgentExecutionContext(
            database=foundation.database,
            ledger=foundation.ledger,
            audit=foundation.audit,
            state=foundation.state,
            approvals=foundation.approvals,
            human_review=foundation.human_review,
            validator=foundation.validator,
            reliability=foundation.reliability,
            security=foundation.security,
            data_directory=resolved_dir,
            wellknown_service=foundation.wellknown,
            sandcovery_service=foundation.sandcovery,
        )
    )

    app = FastAPI(title="EarthTrace Backend API", version="0.4.0")

    @app.middleware("http")
    async def enforce_request_size_limit(request: Request, call_next):
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > foundation.security.max_request_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={
                            "detail": {
                                "code": "SECURITY.REQUEST_SIZE_LIMIT",
                                "message": "HTTP request exceeds configured maximum payload size.",
                            }
                        },
                    )
            except ValueError:
                return JSONResponse(
                    status_code=400,
                    content={"detail": {"code": "SECURITY.INVALID_CONTENT_LENGTH", "message": "Invalid Content-Length header."}},
                )
        raw_body = await request.body()
        if len(raw_body) > foundation.security.max_request_bytes:
            return JSONResponse(
                status_code=413,
                content={
                    "detail": {
                        "code": "SECURITY.REQUEST_SIZE_LIMIT",
                        "message": "HTTP request body exceeds configured maximum payload size.",
                    }
                },
            )
        return await call_next(request)

    def _check_payload(payload: dict[str, object], investigation_id: UUID | None = None) -> None:
        try:
            foundation.security.validate_request_size(
                payload,  # type: ignore[arg-type]
                investigation_id=investigation_id,
            )
            foundation.security.assert_no_secrets(
                payload,
                investigation_id=investigation_id,
            )
        except SecurityPolicyError as exc:
            raise HTTPException(
                status_code=400,
                detail=exc.error.model_dump(mode="json"),
            ) from exc

    @app.post("/investigations", response_model=InvestigationMetadata, status_code=201)
    def create_investigation(request: InvestigationCreateInput) -> InvestigationMetadata:
        _check_payload(request.model_dump(mode="json"))
        try:
            return foundation.create_investigation(request)
        except InvestigationStateError as exc:
            raise HTTPException(status_code=409, detail=exc.error.model_dump(mode="json")) from exc

    @app.get("/investigations/{investigation_id}", response_model=InvestigationStateSnapshot)
    def get_investigation(investigation_id: UUID) -> InvestigationStateSnapshot:
        try:
            return foundation.state.get(investigation_id)
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc

    @app.get("/investigations/{investigation_id}/progress", response_model=InvestigationProgressResponse)
    def get_progress(investigation_id: UUID) -> InvestigationProgressResponse:
        try:
            snap = foundation.state.get(investigation_id)
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        checkpoint = active_orchestrator.get_checkpoint(investigation_id)
        return InvestigationProgressResponse(
            investigation_id=investigation_id,
            status=snap.investigation.status,
            version=snap.version,
            checkpoint=checkpoint,
        )

    @app.post("/investigations/{investigation_id}/run", response_model=InvestigationWorkflowResult)
    def run_investigation(
        investigation_id: UUID,
        body: InvestigationRunAPIRequest,
    ) -> InvestigationWorkflowResult:
        _check_payload(body.model_dump(mode="json"), investigation_id=investigation_id)
        if body.approved_action is not None and body.approved_action.investigation_id != investigation_id:
            raise HTTPException(
                status_code=422,
                detail={"code": "APPROVAL.INVESTIGATION_MISMATCH", "message": "Approved action belongs to a different investigation."},
            )
        if any(claim.investigation_id != investigation_id for claim in body.proposed_claims):
            raise HTTPException(
                status_code=422,
                detail={"code": "CLAIM.INVESTIGATION_MISMATCH", "message": "Proposed claims must belong to the requested investigation."},
            )
        try:
            snap = foundation.state.get(investigation_id)
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        if snap.investigation.status in {
            InvestigationStatus.COMPLETED,
            InvestigationStatus.FAILED,
        }:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "INVESTIGATION.TERMINAL_STATE",
                    "message": f"Investigation is already in terminal state {snap.investigation.status.value}.",
                },
            )
        try:
            sat_req = SatelliteSearchRequest(
                investigation_id=investigation_id,
                area_of_interest=snap.investigation.scope.area_of_interest,
                start_date=body.start_date,
                end_date=body.end_date,
                maximum_cloud_cover_percent=body.maximum_cloud_cover_percent,
                minimum_temporal_separation_days=body.minimum_temporal_separation_days,
                ndvi_change_threshold=body.ndvi_change_threshold,
                minimum_valid_pixels=body.minimum_valid_pixels,
                minimum_valid_pixel_fraction=body.minimum_valid_pixel_fraction,
                require_cloud_mask=body.require_cloud_mask,
                allow_reprojection=body.allow_reprojection,
            )
            wf_req = InvestigationWorkflowRequest(
                investigation_id=investigation_id,
                satellite_request=sat_req,
                context_signals=body.context_signals,
                proposed_claims=body.proposed_claims,
                correction_max_iterations=body.correction_max_iterations,
                data_designation=body.data_designation,
                require_human_approval_for_action=body.require_human_approval_for_action,
                action_approval_id=body.action_approval_id,
                approved_action=body.approved_action,
                idempotency_key=body.idempotency_key,
                discover_external_capabilities=body.discover_external_capabilities,
                capability_needs=body.capability_needs,
            )
            return active_orchestrator.run(wf_req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ReliabilityError as exc:
            status = 409 if "IDEMPOTENCY" in exc.error.code or "UNCERTAIN" in exc.error.code else 503
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc

    @app.post("/investigations/{investigation_id}/cancel", response_model=InvestigationStateSnapshot)
    def cancel_investigation(
        investigation_id: UUID,
        body: CancelInvestigationRequest,
    ) -> InvestigationStateSnapshot:
        _check_payload(body.model_dump(mode="json"), investigation_id=investigation_id)
        try:
            active_orchestrator.cancel(
                investigation_id,
                actor=body.actor,
                reason=body.reason,
            )
            return foundation.state.get(investigation_id)
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 409
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc

    def _list_evidence(
        investigation_id: UUID,
        *,
        evidence_type: EvidenceType | None = None,
        limit: int = 200,
    ) -> EvidenceListResponse:
        try:
            foundation.state.get(investigation_id)
            records = foundation.ledger.list_for_investigation(
                investigation_id,
                evidence_type=evidence_type,
                limit=limit,
            )
            return EvidenceListResponse(
                investigation_id=investigation_id,
                count=len(records),
                records=records,
            )
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        except EvidenceLedgerError as exc:
            raise HTTPException(status_code=500, detail={"code": exc.code, "message": str(exc)}) from exc

    @app.get("/investigations/{investigation_id}/evidence", response_model=EvidenceListResponse)
    def list_all_evidence(
        investigation_id: UUID,
        evidence_type: EvidenceType | None = None,
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> EvidenceListResponse:
        return _list_evidence(investigation_id, evidence_type=evidence_type, limit=limit)

    @app.get("/investigations/{investigation_id}/observations", response_model=EvidenceListResponse)
    def get_observations(investigation_id: UUID) -> EvidenceListResponse:
        return _list_evidence(investigation_id, evidence_type=EvidenceType.OBS)

    @app.get("/investigations/{investigation_id}/changes", response_model=EvidenceListResponse)
    def get_changes(investigation_id: UUID) -> EvidenceListResponse:
        return _list_evidence(investigation_id, evidence_type=EvidenceType.CALC)

    @app.get("/investigations/{investigation_id}/hypotheses", response_model=EvidenceListResponse)
    def get_hypotheses(investigation_id: UUID) -> EvidenceListResponse:
        return _list_evidence(investigation_id, evidence_type=EvidenceType.HYP)

    @app.get("/investigations/{investigation_id}/objections", response_model=EvidenceListResponse)
    def get_objections(investigation_id: UUID) -> EvidenceListResponse:
        try:
            foundation.state.get(investigation_id)
            all_records = foundation.ledger.list_for_investigation(investigation_id, limit=500)
            objection_records = tuple(
                rec
                for rec in all_records
                if rec.evidence_type == EvidenceType.CONFLICT
                or (
                    rec.evidence_type == EvidenceType.TOOL
                    and "objection_id" in rec.structured_result
                )
            )
            return EvidenceListResponse(
                investigation_id=investigation_id,
                count=len(objection_records),
                records=objection_records,
            )
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        except EvidenceLedgerError as exc:
            raise HTTPException(status_code=500, detail={"code": exc.code, "message": str(exc)}) from exc

    @app.post("/investigations/{investigation_id}/approvals", response_model=ApprovalContract, status_code=201)
    def submit_approval(
        investigation_id: UUID,
        body: ApprovalSubmissionRequest,
    ) -> ApprovalContract:
        _check_payload(body.model_dump(mode="json"), investigation_id=investigation_id)
        try:
            action = foundation.approvals.create_action(
                investigation_id=investigation_id,
                action_type=body.action_type,
                canonical_parameters=body.canonical_parameters,  # type: ignore[arg-type]
                action_id=body.action_id,
            )
            return foundation.approvals.record_reviewer_decision(
                action=action,
                decision=body.decision,
                reviewer_identity=body.reviewer_identity,
                expires_at=body.expires_at,
                timestamp=datetime.now(timezone.utc),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ApprovalServiceError as exc:
            code = exc.error.code
            status = (
                401
                if "UNAUTHENTICATED" in code or "AUTHENTICATOR" in code
                else 404
                if "NOT_FOUND" in code
                else 409
            )
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc

    @app.post(
        "/investigations/{investigation_id}/human-review",
        response_model=HumanReviewSubmissionResponse,
        status_code=201,
    )
    def submit_human_review(
        investigation_id: UUID,
        body: HumanReviewSubmissionRequest,
    ) -> HumanReviewSubmissionResponse:
        _check_payload(body.model_dump(mode="json"), investigation_id=investigation_id)
        try:
            snap = foundation.state.get(investigation_id)
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        try:
            decision = HumanReviewDecision(
                investigation_id=investigation_id,
                reviewer_identity=body.reviewer_identity,
                decision=body.decision,
                related_evidence_ids=body.related_evidence_ids,
                comments=body.comments,
                timestamp=datetime.now(timezone.utc),
            )
            saved = foundation.human_review.record_decision(decision)
            current_status = snap.investigation.status
            if body.complete_investigation:
                validation_id = body.validation_evidence_id
                if validation_id is None:
                    post_review_validation = foundation.validate(
                        ValidationRequest(
                            investigation_id=investigation_id,
                            claims=(
                                MaterialClaim(
                                    investigation_id=investigation_id,
                                    statement="Human-reviewed investigation evidence.",
                                    claim_type=ClaimType.OBSERVATION,
                                    evidence_ids=(*body.related_evidence_ids, saved.evidence_id),
                                ),
                            ),
                        )
                    )
                    validation_id = post_review_validation.validation_evidence_id
                updated = foundation.state.transition(
                    InvestigationTransitionRequest(
                        investigation_id=investigation_id,
                        expected_state=snap.investigation.status,
                        expected_version=snap.version,
                        next_state=InvestigationStatus.COMPLETED,
                        actor=body.reviewer_identity,
                        actor_type=AuditActorType.HUMAN,
                        reason="Authenticated human review completion requested.",
                        validation_evidence_id=validation_id,
                        human_review_evidence_id=saved.evidence_id,
                    )
                )
                current_status = updated.investigation.status
            return HumanReviewSubmissionResponse(
                human_review_evidence=saved,
                investigation_status=current_status,
            )
        except HumanReviewError as exc:
            code = exc.error.code
            status = (
                401
                if "UNAUTHENTICATED" in code or "AUTHENTICATOR" in code or "AUTHENTICATION" in code
                else 409
            )
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        except InvestigationStateError as exc:
            raise HTTPException(status_code=409, detail=exc.error.model_dump(mode="json")) from exc

    @app.post(
        "/investigations/{investigation_id}/wellknown/discover",
        response_model=WellknownDiscoveryResult,
    )
    def discover_wellknown_capabilities(
        investigation_id: UUID,
        body: WellknownDiscoverAPIRequest,
    ) -> WellknownDiscoveryResult:
        _check_payload(body.model_dump(mode="json"), investigation_id=investigation_id)
        try:
            snap = foundation.state.get(investigation_id)
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        if snap.investigation.status == InvestigationStatus.CANCELLED:
            raise HTTPException(
                status_code=409,
                detail={"code": "INVESTIGATION.CANCELLED", "message": "Cannot run discovery on a cancelled investigation."},
            )
        queries = body.queries if body.queries else DEFAULT_INVESTIGATION_CAPABILITY_NEEDS
        try:
            return active_orchestrator.discover_external_capabilities(
                investigation_id,
                queries=queries,
                verify_top_status=body.verify_top_status,
            )
        except SecurityPolicyError as exc:
            raise HTTPException(status_code=403, detail=exc.error.model_dump(mode="json")) from exc
        except WellknownError as exc:
            raise HTTPException(status_code=502, detail=exc.error.model_dump(mode="json")) from exc

    @app.post(
        "/investigations/{investigation_id}/sandcovery/execute",
        response_model=SandcoveryWorkloadExecutionReport,
    )
    def execute_sandcovery_workload(
        investigation_id: UUID,
        body: SandcoveryExecuteAPIRequest,
    ) -> SandcoveryWorkloadExecutionReport:
        _check_payload(body.model_dump(mode="json"), investigation_id=investigation_id)
        try:
            snap = foundation.state.get(investigation_id)
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        if snap.investigation.status in {
            InvestigationStatus.CANCELLED,
            InvestigationStatus.COMPLETED,
            InvestigationStatus.FAILED,
        }:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "INVESTIGATION.TERMINAL_OR_CANCELLED",
                    "message": f"Cannot execute remote workload while investigation is {snap.investigation.status.value}.",
                },
            )
        try:
            remote_req = SandcoveryRemoteExecutionRequest(
                investigation_id=investigation_id,
                manifest=body.manifest,
                slug=body.slug,
                selected_slug=body.selected_slug,
                ttl_seconds=body.ttl_seconds,
                max_permitted_ttl_seconds=body.max_permitted_ttl_seconds,
                execution_timeout_seconds=body.execution_timeout_seconds,
                max_transfer_bytes=body.max_transfer_bytes,
                spending_policy=body.spending_policy,
                max_estimated_micro_usd=body.max_estimated_micro_usd,
                approval_id=body.approval_id,
                action_id=body.action_id,
                idempotency_key=body.idempotency_key,
            )
            return active_orchestrator.execute_remote_manifest_workload(
                remote_req,
                require_human_approval=True,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except SecurityPolicyError as exc:
            raise HTTPException(status_code=403, detail=exc.error.model_dump(mode="json")) from exc
        except ApprovalServiceError as exc:
            code = exc.error.code
            status = 409 if "REPLAY" in code or "DISPATCH" in code else 403
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        except RemoteWorkloadExecutionError as exc:
            code = exc.error.code
            status = (
                403
                if "APPROVAL" in code or code.startswith("COST.")
                else 409
                if "CANCELLED" in code or "TERMINAL" in code
                else 404
                if "NOT_FOUND" in code
                else 422
            )
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        except ReliabilityError as exc:
            status = 409 if "IDEMPOTENCY" in exc.error.code or "UNCERTAIN" in exc.error.code else 503
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc

    @app.get("/investigations/{investigation_id}/report", response_model=ReportResponse)
    def get_report(investigation_id: UUID) -> ReportResponse:
        try:
            foundation.state.get(investigation_id)
            tool_records = foundation.ledger.list_for_investigation(
                investigation_id,
                evidence_type=EvidenceType.TOOL,
                limit=200,
            )
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        report_records = [
            rec
            for rec in tool_records
            if "report_id" in rec.structured_result and "sections" in rec.structured_result
        ]
        if not report_records:
            raise HTTPException(
                status_code=404,
                detail={"code": "REPORT.NOT_FOUND", "message": "No investigation report has been generated yet."},
            )
        latest = report_records[-1]
        return ReportResponse(
            investigation_id=investigation_id,
            report_evidence_id=latest.evidence_id,
            report=latest.structured_result,
        )

    @app.get("/investigations/{investigation_id}/audit", response_model=AuditListResponse)
    def get_audit(
        investigation_id: UUID,
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> AuditListResponse:
        try:
            foundation.state.get(investigation_id)
            events = foundation.audit.list_for_investigation(investigation_id, limit=limit)
            return AuditListResponse(
                investigation_id=investigation_id,
                count=len(events),
                events=events,
            )
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc

    return app
