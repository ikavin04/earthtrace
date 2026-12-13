"""FastAPI application exposing typed, server-enforced EarthTrace endpoints."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from agents.base import AgentExecutionContext
from agents.investigation_orchestrator import InvestigationOrchestrator
from evidence.ledger import EvidenceLedgerError
from satellite.aoi import validate_aoi, validate_geojson_polygon
from satellite.errors import SatelliteServiceError
from satellite.provider import EarthSearchProvider
from satellite.remote_workload import RemoteWorkloadExecutionError
from satellite.retrieval import CogAssetRetriever
from satellite.sandcovery_runner import DEFAULT_EXECUTION_LOG
from services.approval import ApprovalServiceError
from services.evidence_policy_validator import EvidencePolicyValidationError
from services.foundation import EarthTraceFoundation
from services.human_review import HumanReviewError
from services.investigation_state import TRANSITIONS, InvestigationStateError
from services.provenance import (
    AuthoritativeProvenanceStatus,
    AuthoritativeProvenanceSummary,
    resolve_investigation_provenance,
)
from services.reliability_supervisor import ReliabilityError
from services.security_policy_supervisor import SecurityPolicyError
from services.wellknown import DEFAULT_INVESTIGATION_CAPABILITY_NEEDS, WellknownError
from shared.contracts import (
    ApprovalDecision,
    AreaOfInterest,
    AuditActorType,
    ClaimType,
    DataDesignation,
    EvidenceRecord,
    EvidenceType,
    EvidenceVerificationStatus,
    HumanReviewDecision,
    HumanReviewOutcome,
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
    ValidationStatus,
)

from .schemas import (
    AOIValidateAPIRequest,
    AOIValidateAPIResponse,
    ApprovalContract,
    ApprovalListResponse,
    ApprovalRecordWithExecution,
    ApprovalSubmissionRequest,
    AuditListResponse,
    CancelInvestigationRequest,
    EvidenceListResponse,
    HealthStatusResponse,
    HumanReviewSubmissionRequest,
    HumanReviewSubmissionResponse,
    InvestigationListItem,
    InvestigationListResponse,
    InvestigationProgressResponse,
    InvestigationRunAPIRequest,
    ReportResponse,
    SandcoveryExecuteAPIRequest,
    SandcoveryExecutionLogEntry,
    SandcoveryExecutionLogResponse,
    SandcoveryWorkloadExecutionReport,
    SettingsStatusResponse,
    WellknownDiscoverAPIRequest,
    WellknownDiscoveryResult,
)


def _default_cors_origins() -> tuple[str, ...]:
    raw = os.getenv("EARTHTRACE_CORS_ORIGINS", "").strip()
    if raw:
        return tuple(origin.strip() for origin in raw.split(",") if origin.strip())
    return ("http://localhost:3000", "http://127.0.0.1:3000")


def create_app(
    foundation: EarthTraceFoundation,
    *,
    orchestrator: InvestigationOrchestrator | None = None,
    data_directory: str | Path | None = None,
    cors_origins: tuple[str, ...] | None = None,
) -> FastAPI:
    """Create a FastAPI app wired to deterministic backend services."""
    resolved_cors_origins = cors_origins if cors_origins is not None else _default_cors_origins()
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

    app = FastAPI(title="EarthTrace Backend API", version="0.6.0")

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
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved_cors_origins),
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )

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

    @app.get("/health", response_model=HealthStatusResponse)
    def get_health() -> HealthStatusResponse:
        try:
            with foundation.database.transaction(write=False) as connection:
                connection.execute("SELECT 1").fetchone()
                version_row = connection.execute("PRAGMA user_version").fetchone()
                schema_version = int(version_row[0]) if version_row else 0
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "HEALTH.DATABASE_UNAVAILABLE", "message": f"Database check failed: {exc}"},
            ) from exc
        return HealthStatusResponse(
            status="ok",
            database_ok=True,
            schema_version=schema_version,
            reviewer_authenticator_configured=(
                foundation.human_review._reviewer_authenticator is not None
            ),
        )

    @app.get("/settings", response_model=SettingsStatusResponse)
    def get_settings() -> SettingsStatusResponse:
        auth_configured = foundation.human_review._reviewer_authenticator is not None
        return SettingsStatusResponse(
            auth_mode=(
                "host_injected_or_local_dev_allowlist"
                if auth_configured
                else "unconfigured_fail_closed"
            ),
            oidc_jwt_implemented=False,
            reviewer_authenticator_configured=auth_configured,
            sandcovery_default_policy="FREE_ONLY",
            allow_paid_sandcovery=bool(foundation.sandcovery._allow_paid_policies),
            supported_satellite_indices=("NDVI",),
            unsupported_modalities=("NBR", "Sentinel-1 SAR"),
            jurisdiction_adapter_mode="adapter_interface_only",
            official_records_adapter_mode="adapter_interface_only",
            max_request_bytes=foundation.security.max_request_bytes,
            cors_origins=resolved_cors_origins,
        )

    @app.post("/aoi/validate", response_model=AOIValidateAPIResponse)
    def validate_aoi_endpoint(body: AOIValidateAPIRequest) -> AOIValidateAPIResponse:
        _check_payload(body.model_dump(mode="json"))
        try:
            aoi: AreaOfInterest | None = body.area_of_interest
            if aoi is None and body.geojson is not None:
                raw_geo = body.geojson
                if raw_geo.get("type") == "Feature" and isinstance(raw_geo.get("geometry"), dict):
                    raw_geo = raw_geo["geometry"]
                geom_type = raw_geo.get("type") if isinstance(raw_geo, dict) else None
                if geom_type == "Point":
                    coords = raw_geo.get("coordinates")
                    if not isinstance(coords, list) or len(coords) != 2:
                        raise SatelliteServiceError(
                            "SATELLITE.AOI_INVALID",
                            "GeoJSON Point coordinates must be [longitude, latitude].",
                        )
                    aoi = AreaOfInterest(
                        geometry_type="Point",
                        coordinates=[float(coords[0]), float(coords[1])],
                        coordinate_reference_system=body.crs,
                    )
                else:
                    aoi = validate_geojson_polygon(raw_geo, crs=body.crs)
            if aoi is None:
                return AOIValidateAPIResponse(
                    valid=False,
                    error_code="SATELLITE.AOI_INVALID",
                    message="Provide either an AreaOfInterest payload or a GeoJSON geometry.",
                )
            if aoi.geometry_type == "Point":
                return AOIValidateAPIResponse(
                    valid=True,
                    area_of_interest=aoi,
                    geojson_geometry={
                        "type": "Point",
                        "coordinates": [float(aoi.coordinates[0]), float(aoi.coordinates[1])],
                    },
                    area_km2=None,
                    supports_satellite_raster_analysis=False,
                    message=(
                        "Valid Point AOI. Note: Sentinel-2 NDVI raster change detection requires "
                        "a Polygon or BoundingBox AOI."
                    ),
                )
            geojson_geom, area_km2 = validate_aoi(
                aoi,
                maximum_area_km2=body.maximum_area_km2,
            )
            return AOIValidateAPIResponse(
                valid=True,
                area_of_interest=aoi,
                geojson_geometry=geojson_geom,
                area_km2=round(area_km2, 6),
                supports_satellite_raster_analysis=True,
                message=f"Valid {aoi.geometry_type} AOI ({area_km2:.4f} km^2).",
            )
        except SatelliteServiceError as exc:
            return AOIValidateAPIResponse(
                valid=False,
                error_code=exc.error.code,
                message=exc.error.message,
            )
        except (ValidationError, TypeError, ValueError) as exc:
            return AOIValidateAPIResponse(
                valid=False,
                error_code="SATELLITE.AOI_INVALID",
                message=str(exc),
            )

    @app.get("/investigations", response_model=InvestigationListResponse)
    def list_investigations(
        status: InvestigationStatus | None = None,
        search: str | None = Query(default=None, max_length=200),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> InvestigationListResponse:
        search_term = search.strip().lower() if search and search.strip() else None
        items: list[InvestigationListItem] = []
        with foundation.database.transaction(write=False) as connection:
            rows = connection.execute(
                "SELECT investigation_id, status, version, metadata_json, updated_at "
                "FROM investigations ORDER BY updated_at DESC"
            ).fetchall()
            for row in rows:
                inv_status = InvestigationStatus(row["status"])
                if status is not None and inv_status != status:
                    continue
                meta_dict = InvestigationMetadata.model_validate_json(row["metadata_json"]).model_dump(
                    mode="python"
                )
                meta_dict["status"] = inv_status
                meta_dict["updated_at"] = datetime.fromisoformat(row["updated_at"])
                meta = InvestigationMetadata.model_validate(meta_dict)
                if search_term is not None:
                    haystack = (
                        f"{meta.investigation_id} {meta.scope.title} {meta.scope.description} {meta.created_by}"
                    ).lower()
                    if search_term not in haystack:
                        continue

                inv_id_str = str(meta.investigation_id)
                ev_rows = connection.execute(
                    "SELECT evidence_type, record_json FROM evidence_records WHERE investigation_id = ? ORDER BY rowid ASC",
                    (inv_id_str,),
                ).fetchall()
                obs_count = 0
                chg_count = 0
                conflict_count = 0
                has_report = False
                pct_change: float | None = None
                area_m2: float | None = None
                parsed_records: list[EvidenceRecord] = []
                review_status = "PENDING"
                for ev in ev_rows:
                    ev_type = ev["evidence_type"]
                    try:
                        parsed_rec = EvidenceRecord.model_validate_json(ev["record_json"])
                        parsed_records.append(parsed_rec)
                    except ValidationError:
                        parsed_rec = None
                    if ev_type == EvidenceType.OBS.value:
                        obs_count += 1
                    elif ev_type == EvidenceType.CALC.value:
                        chg_count += 1
                        if parsed_rec is not None:
                            sr = parsed_rec.structured_result
                            if isinstance(sr.get("percent_valid_area_affected"), (int, float)):
                                pct_change = float(sr["percent_valid_area_affected"])
                            if isinstance(sr.get("potential_change_area_m2"), (int, float)):
                                area_m2 = float(sr["potential_change_area_m2"])
                    elif ev_type == EvidenceType.CONFLICT.value:
                        conflict_count += 1
                    elif ev_type == EvidenceType.HUMAN.value:
                        if parsed_rec is not None:
                            dec = parsed_rec.structured_result.get("decision")
                            if isinstance(dec, str):
                                review_status = dec
                    elif ev_type == EvidenceType.TOOL.value:
                        if parsed_rec is not None:
                            sr = parsed_rec.structured_result
                            if "report_id" in sr and "sections" in sr:
                                has_report = True
                            if "objection_id" in sr:
                                conflict_count += 1

                provenance = resolve_investigation_provenance(parsed_records)
                designation: DataDesignation | None = (
                    DataDesignation(provenance.status.value)
                    if provenance.status
                    in {
                        AuthoritativeProvenanceStatus.REAL,
                        AuthoritativeProvenanceStatus.SYNTHETIC,
                    }
                    else None
                )

                audit_row = connection.execute(
                    "SELECT MAX(timestamp) AS latest_ts FROM audit_events WHERE investigation_id = ?",
                    (inv_id_str,),
                ).fetchone()
                latest_at = (
                    datetime.fromisoformat(audit_row["latest_ts"])
                    if audit_row is not None and audit_row["latest_ts"]
                    else meta.updated_at
                )
                items.append(
                    InvestigationListItem(
                        investigation=meta,
                        version=int(row["version"]),
                        evidence_count=len(ev_rows),
                        observation_count=obs_count,
                        change_count=chg_count,
                        conflict_count=conflict_count,
                        latest_activity_at=latest_at,
                        potential_change_percent=pct_change,
                        potential_change_area_m2=area_m2,
                        data_designation=designation,
                        provenance=provenance,
                        review_status=review_status,
                        has_report=has_report,
                    )
                )
                if len(items) >= limit:
                    break
        return InvestigationListResponse(count=len(items), items=tuple(items))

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
            InvestigationStatus.CANCELLED,
        }:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "INVESTIGATION.TERMINAL_STATE",
                    "message": f"Investigation is already in terminal state {snap.investigation.status.value}.",
                },
            )
        is_real_pipeline = (
            active_orchestrator._context.provider_factory is EarthSearchProvider
            and active_orchestrator._context.retriever_factory is CogAssetRetriever
        )
        if body.data_designation == DataDesignation.REAL and not is_real_pipeline:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "PROVENANCE.CLIENT_OVERRIDE_FORBIDDEN",
                    "message": "Client requests cannot declare REAL data designation when the backend is not wired to a verified real external satellite pipeline.",
                },
            )
        resolved_designation = (
            body.data_designation
            if body.data_designation is not None
            else (DataDesignation.REAL if is_real_pipeline else DataDesignation.SYNTHETIC)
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
                data_designation=resolved_designation,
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
        except SecurityPolicyError as exc:
            raise HTTPException(status_code=403, detail=exc.error.model_dump(mode="json")) from exc
        except WellknownError as exc:
            raise HTTPException(status_code=502, detail=exc.error.model_dump(mode="json")) from exc
        except InvestigationStateError as exc:
            raise HTTPException(status_code=409, detail=exc.error.model_dump(mode="json")) from exc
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
            all_records = foundation.ledger.list_for_investigation(
                investigation_id,
                limit=1000,
            )
            provenance = resolve_investigation_provenance(all_records)
            records = (
                tuple(r for r in all_records if r.evidence_type == evidence_type)[:limit]
                if evidence_type is not None
                else all_records[:limit]
            )
            return EvidenceListResponse(
                investigation_id=investigation_id,
                count=len(records),
                records=records,
                provenance=provenance,
            )
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        except EvidenceLedgerError as exc:
            raise HTTPException(status_code=500, detail={"code": exc.code, "message": str(exc)}) from exc

    @app.get("/investigations/{investigation_id}/provenance", response_model=AuthoritativeProvenanceSummary)
    def get_investigation_provenance(investigation_id: UUID) -> AuthoritativeProvenanceSummary:
        try:
            foundation.state.get(investigation_id)
            records = foundation.ledger.list_for_investigation(investigation_id, limit=1000)
            return resolve_investigation_provenance(records)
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

    @app.get("/investigations/{investigation_id}/approvals", response_model=ApprovalListResponse)
    def list_approvals(investigation_id: UUID) -> ApprovalListResponse:
        try:
            foundation.state.get(investigation_id)
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc

        decided_action_ids: set[str] = set()
        records: list[ApprovalRecordWithExecution] = []
        with foundation.database.transaction(write=False) as connection:
            rows = connection.execute(
                """
                SELECT a.approval_id, a.investigation_id, a.action_id, a.action_hash,
                       a.action_type, a.canonical_parameters_json, a.decision,
                       a.reviewer_identity, a.timestamp, a.expires_at,
                       e.status AS exec_status, e.error_code AS exec_error_code
                FROM approvals a
                LEFT JOIN action_executions e
                    ON a.approval_id = e.approval_id
                WHERE a.investigation_id = ?
                ORDER BY a.timestamp DESC
                """,
                (str(investigation_id),),
            ).fetchall()
            for row in rows:
                decided_action_ids.add(row["action_id"])
                contract = ApprovalContract(
                    approval_id=UUID(row["approval_id"]),
                    investigation_id=UUID(row["investigation_id"]),
                    action_id=UUID(row["action_id"]),
                    action_hash=row["action_hash"],
                    decision=ApprovalDecision(row["decision"]),
                    reviewer_identity=row["reviewer_identity"],
                    timestamp=datetime.fromisoformat(row["timestamp"]),
                    expires_at=datetime.fromisoformat(row["expires_at"]),
                )
                try:
                    canonical_params = json.loads(row["canonical_parameters_json"])
                except ValueError:
                    canonical_params = {}
                records.append(
                    ApprovalRecordWithExecution(
                        approval=contract,
                        action_type=row["action_type"],
                        canonical_parameters=canonical_params if isinstance(canonical_params, dict) else {},
                        execution_status=row["exec_status"] or "PENDING_DISPATCH",
                        execution_error_code=row["exec_error_code"],
                    )
                )

        pending_actions = []
        seen_pending: set[str] = set()
        tool_records = foundation.ledger.list_for_investigation(
            investigation_id,
            evidence_type=EvidenceType.TOOL,
            limit=200,
        )
        for rec in tool_records:
            candidate = rec.structured_result.get("proposed_action")
            if isinstance(candidate, dict):
                aid = str(candidate.get("action_id", ""))
                if aid and aid not in decided_action_ids and aid not in seen_pending:
                    try:
                        from shared.contracts import CanonicalAction

                        parsed_action = CanonicalAction.model_validate(candidate)
                        if parsed_action.investigation_id == investigation_id:
                            pending_actions.append(parsed_action)
                            seen_pending.add(aid)
                    except ValidationError:
                        pass

        return ApprovalListResponse(
            investigation_id=investigation_id,
            count=len(records),
            records=tuple(records),
            pending_actions=tuple(pending_actions),
        )

    @app.get("/sandcovery/executions", response_model=SandcoveryExecutionLogResponse)
    def get_sandcovery_execution_status() -> SandcoveryExecutionLogResponse:
        entries: list[SandcoveryExecutionLogEntry] = []
        if DEFAULT_EXECUTION_LOG.is_file():
            try:
                for raw_line in DEFAULT_EXECUTION_LOG.read_text(encoding="utf-8").splitlines():
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    parsed = json.loads(stripped)
                    if not isinstance(parsed, dict):
                        continue
                    entries.append(
                        SandcoveryExecutionLogEntry(
                            timestamp=str(parsed.get("timestamp", "")),
                            sandbox_id=str(parsed["sandbox_id"]) if parsed.get("sandbox_id") is not None else None,
                            provider=str(parsed["provider"]) if parsed.get("provider") is not None else None,
                            exit_code=int(parsed["exit_code"]) if isinstance(parsed.get("exit_code"), int) else None,
                            execution_status=str(parsed.get("execution_status", "unknown")),
                            cleanup_status=str(parsed.get("cleanup_status", "unknown")),
                            duration_seconds=(
                                float(parsed["duration_seconds"])
                                if isinstance(parsed.get("duration_seconds"), (int, float))
                                else None
                            ),
                        )
                    )
            except (OSError, ValueError):
                pass
        return SandcoveryExecutionLogResponse(
            default_spending_policy="FREE_ONLY",
            allow_paid_sandcovery=bool(foundation.sandcovery._allow_paid_policies),
            live_verification_status=(
                "NOT RUN — preflight authentication verified on 2026-12-12; "
                "live Phase 5 file transfer and comparison remain unverified without confirmed free vCPUh allowance."
            ),
            legacy_log_disclaimer=(
                "Historical sandcovery-executions.jsonl entries are from legacy Phase 1/2 runner invocations "
                "(create -> exec -> destroy); they do not prove Phase 5 file transfer, output hash validation, "
                "or local-vs-remote comparison."
            ),
            count=len(entries),
            entries=tuple(reversed(entries)),
        )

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
            foundation.human_review.authenticate_reviewer(decision)

            if body.complete_investigation:
                if body.decision != HumanReviewOutcome.APPROVED:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "INVESTIGATION.COMPLETION_REQUIRES_APPROVAL",
                            "message": "Cannot complete an investigation without an APPROVED human review decision.",
                        },
                    )
                if InvestigationStatus.COMPLETED not in TRANSITIONS.get(
                    snap.investigation.status, frozenset()
                ):
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "INVESTIGATION.INVALID_TRANSITION",
                            "message": f"Investigation cannot transition to COMPLETED from {snap.investigation.status.value}.",
                        },
                    )
                if body.validation_evidence_id is not None:
                    try:
                        val_rec = foundation.ledger.get(body.validation_evidence_id)
                    except EvidenceLedgerError as exc:
                        raise HTTPException(
                            status_code=422 if exc.code == "EVIDENCE.NOT_FOUND" else 500,
                            detail={
                                "code": "INVESTIGATION.EVIDENCE_NOT_RECORDED",
                                "message": "Referenced validation evidence could not be found.",
                            },
                        ) from exc
                    if (
                        val_rec.investigation_id != investigation_id
                        or val_rec.evidence_type != EvidenceType.TOOL
                        or val_rec.verification_status != EvidenceVerificationStatus.VERIFIED
                        or val_rec.structured_result.get("validation_status") != "PASSED"
                    ):
                        raise HTTPException(
                            status_code=409,
                            detail={
                                "code": "INVESTIGATION.EVIDENCE_NOT_RECORDED",
                                "message": "Referenced validation evidence does not represent a passed verification for this investigation.",
                            },
                        )
                elif body.related_evidence_ids:
                    pre_report = foundation.validator.validate(
                        ValidationRequest(
                            investigation_id=investigation_id,
                            claims=(
                                MaterialClaim(
                                    investigation_id=investigation_id,
                                    statement="Human-reviewed investigation evidence.",
                                    claim_type=ClaimType.OBSERVATION,
                                    evidence_ids=body.related_evidence_ids,
                                ),
                            ),
                        )
                    )
                    blocking_findings = [
                        f.code
                        for f in pre_report.findings
                        if f.code != "EVIDENCE.UNVERIFIED_SUPPORT"
                    ]
                    if blocking_findings:
                        raise HTTPException(
                            status_code=422,
                            detail={
                                "code": "VALIDATION.FAILED",
                                "message": "Related evidence failed deterministic policy validation before completion.",
                                "findings": blocking_findings,
                            },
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
                    if post_review_validation.status != ValidationStatus.PASSED:
                        raise HTTPException(
                            status_code=422,
                            detail={
                                "code": "VALIDATION.FAILED",
                                "message": "Post-review evidence validation did not pass.",
                            },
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
        except EvidencePolicyValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail={"code": "VALIDATION.PERSISTENCE_FAILED", "message": str(exc)},
            ) from exc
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
            all_records = foundation.ledger.list_for_investigation(
                investigation_id,
                limit=1000,
            )
        except InvestigationStateError as exc:
            status = 404 if exc.error.code == "INVESTIGATION.NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail=exc.error.model_dump(mode="json")) from exc
        report_records = [
            rec
            for rec in all_records
            if rec.evidence_type == EvidenceType.TOOL
            and "report_id" in rec.structured_result
            and "sections" in rec.structured_result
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
            provenance=resolve_investigation_provenance(all_records),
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
