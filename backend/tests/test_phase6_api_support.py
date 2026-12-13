"""Tests for Phase 6 frontend support routes, CORS, security headers, and AOI validation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import tempfile
import unittest

from fastapi.testclient import TestClient
from unittest.mock import patch
from uuid import uuid4

from agents.base import AgentExecutionContext
from agents.investigation_orchestrator import InvestigationOrchestrator
from agents.satellite_intelligence import run_satellite_intelligence
from api.app import create_app
from satellite.provider import EARTH_SEARCH_PROVIDER, EarthSearchProvider, SENTINEL_COLLECTION
from satellite.retrieval import CogAssetRetriever
from services.evidence_policy_validator import EvidencePolicyValidationError
from services.foundation import EarthTraceFoundation
from services.investigation_state import InvestigationStateError
from services.provenance import (
    AuthoritativeProvenanceStatus,
    TRUSTED_ASSET_HOST,
    TRUSTED_STAC_ENDPOINT,
    resolve_investigation_provenance,
    validate_real_observation_authenticity,
)
from services.reliability_supervisor import FailureCategory, ReliabilityError
from services.security_policy_supervisor import SecurityPolicyError
from services.wellknown import WellknownError
from shared.contracts import (
    AuditActorType,
    AuditEventType,
    DataDesignation,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    InvestigationStatus,
    InvestigationTransitionRequest,
    SatelliteAnalysisResult,
    SatelliteIntelligenceInput,
    SatelliteRasterMetadata,
    SatelliteSearchRequest,
    CloudMaskStatus,
    SourceProvenance,
)
from tests.test_phase4_reliability_security_api import SyntheticRasterFixture, _aoi


class Phase6BackendSupportTests(unittest.TestCase):
    def test_health_settings_aoi_validate_list_approvals_sandcovery_and_headers(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            fixture = SyntheticRasterFixture(root / "synthetic")
            with EarthTraceFoundation(
                root / "phase6_api.sqlite3",
                reviewer_authenticator=lambda identity: identity == "verified-reviewer",
            ) as foundation:
                class FakeProvider:
                    def search(self, _req):
                        return (fixture.pair.earlier, fixture.pair.later)

                    def close(self):
                        return None

                class FakeRetriever:
                    def __init__(self, *, data_directory, **_kw):
                        self.data_directory = Path(data_directory)
                        self.assets = {
                            (str(a.observation.observation_id), a.band): a
                            for a in fixture.assets
                        }

                    def retrieve(self, obs, band, _req, *, run_id):
                        a = self.assets[(str(obs.observation_id), band)]
                        target = self.data_directory / run_id / str(obs.observation_id) / f"{band}.tif"
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(a.path, target)
                        return a.__class__(
                            observation=a.observation,
                            band=a.band,
                            retrieved_at=a.retrieved_at,
                            path=target,
                            sha256=a.sha256,
                            byte_size=target.stat().st_size,
                            crs=a.crs,
                            width=a.width,
                            height=a.height,
                            transform=a.transform,
                            nodata=a.nodata,
                            scales=a.scales,
                            offsets=a.offsets,
                        )

                    def close(self):
                        return None

                orchestrator = InvestigationOrchestrator(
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
                        data_directory=root / "runs",
                        provider_factory=FakeProvider,
                        retriever_factory=FakeRetriever,
                    )
                )
                app = create_app(foundation, orchestrator=orchestrator)
                client = TestClient(app)

                # 1) Health, settings, CORS, and security headers
                health = client.get("/health", headers={"Origin": "http://localhost:3000"})
                self.assertEqual(health.status_code, 200)
                self.assertTrue(health.json()["database_ok"])
                self.assertEqual(health.json()["schema_version"], 3)
                self.assertTrue(health.json()["reviewer_authenticator_configured"])
                self.assertEqual(health.headers.get("x-content-type-options"), "nosniff")
                self.assertEqual(health.headers.get("x-frame-options"), "DENY")
                self.assertEqual(health.headers.get("access-control-allow-origin"), "http://localhost:3000")

                settings = client.get("/settings")
                self.assertEqual(settings.status_code, 200)
                s_body = settings.json()
                self.assertFalse(s_body["oidc_jwt_implemented"])
                self.assertEqual(s_body["sandcovery_default_policy"], "FREE_ONLY")
                self.assertFalse(s_body["allow_paid_sandcovery"])
                self.assertEqual(s_body["supported_satellite_indices"], ["NDVI"])
                self.assertEqual(s_body["unsupported_modalities"], ["NBR", "Sentinel-1 SAR"])

                # 2) AOI validation rejects invalid polygons & oversized polygons via backend services
                valid_poly = client.post(
                    "/aoi/validate",
                    json={
                        "geojson": {
                            "type": "Polygon",
                            "coordinates": [[[77.58, 12.96], [77.59, 12.96], [77.59, 12.97], [77.58, 12.97], [77.58, 12.96]]],
                        }
                    },
                )
                self.assertEqual(valid_poly.status_code, 200)
                self.assertTrue(valid_poly.json()["valid"])
                self.assertTrue(valid_poly.json()["supports_satellite_raster_analysis"])
                self.assertGreater(valid_poly.json()["area_km2"], 0)

                valid_point = client.post(
                    "/aoi/validate",
                    json={"geojson": {"type": "Point", "coordinates": [77.58, 12.96]}},
                )
                self.assertEqual(valid_point.status_code, 200)
                self.assertTrue(valid_point.json()["valid"])
                self.assertFalse(valid_point.json()["supports_satellite_raster_analysis"])

                bowtie_poly = client.post(
                    "/aoi/validate",
                    json={
                        "geojson": {
                            "type": "Polygon",
                            "coordinates": [[[0.0, 0.0], [0.02, 0.02], [0.02, 0.0], [0.0, 0.02], [0.0, 0.0]]],
                        }
                    },
                )
                self.assertEqual(bowtie_poly.status_code, 200)
                self.assertFalse(bowtie_poly.json()["valid"])
                self.assertIn("AOI", bowtie_poly.json()["error_code"])

                out_of_range = client.post(
                    "/aoi/validate",
                    json={
                        "geojson": {
                            "type": "Polygon",
                            "coordinates": [[[190.0, 0.0], [191.0, 0.0], [191.0, 1.0], [190.0, 1.0], [190.0, 0.0]]],
                        }
                    },
                )
                self.assertEqual(out_of_range.status_code, 200)
                self.assertFalse(out_of_range.json()["valid"])

                # 3) Create & run investigation, verify list + approvals endpoints
                created = client.post(
                    "/investigations",
                    json={
                        "scope": {
                            "title": "Phase 6 Dashboard Integration Check",
                            "description": "Verify list summary and approvals routes.",
                            "area_of_interest": _aoi().model_dump(),
                        },
                        "created_by": "phase6-operator",
                    },
                )
                self.assertEqual(created.status_code, 201)
                inv_id = created.json()["investigation_id"]

                run_resp = client.post(
                    f"/investigations/{inv_id}/run",
                    json={
                        "start_date": "2021-01-01T00:00:00Z",
                        "end_date": "2024-01-01T00:00:00Z",
                        "ndvi_change_threshold": 0.15,
                        "data_designation": "SYNTHETIC",
                    },
                )
                self.assertEqual(run_resp.status_code, 200)

                listed = client.get("/investigations", params={"search": "Dashboard"})
                self.assertEqual(listed.status_code, 200)
                self.assertEqual(listed.json()["count"], 1)
                summary = listed.json()["items"][0]
                self.assertEqual(summary["investigation"]["investigation_id"], inv_id)
                self.assertGreater(summary["evidence_count"], 5)
                self.assertEqual(summary["change_count"], 1)
                self.assertTrue(summary["has_report"])
                self.assertEqual(summary["review_status"], "PENDING")
                self.assertEqual(summary["data_designation"], "SYNTHETIC")

                # Approvals queue shows pending proposed_action from public records draft, and records approval
                approvals_before = client.get(f"/investigations/{inv_id}/approvals")
                self.assertEqual(approvals_before.status_code, 200)
                pending = approvals_before.json()["pending_actions"]
                self.assertGreaterEqual(len(pending), 1)
                target_action = pending[0]

                approved = client.post(
                    f"/investigations/{inv_id}/approvals",
                    json={
                        "action_type": target_action["action_type"],
                        "canonical_parameters": target_action["canonical_parameters"],
                        "action_id": target_action["action_id"],
                        "decision": "APPROVED",
                        "reviewer_identity": "verified-reviewer",
                        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
                    },
                )
                self.assertEqual(approved.status_code, 201)

                approvals_after = client.get(f"/investigations/{inv_id}/approvals")
                self.assertEqual(approvals_after.status_code, 200)
                self.assertEqual(approvals_after.json()["count"], 1)
                self.assertEqual(approvals_after.json()["records"][0]["execution_status"], "PENDING_DISPATCH")
                self.assertEqual(approvals_after.json()["pending_actions"], [])

                # 4) Sandcovery execution status endpoint is read-only & honest
                sc_status = client.get("/sandcovery/executions")
                self.assertEqual(sc_status.status_code, 200)
                self.assertEqual(sc_status.json()["default_spending_policy"], "FREE_ONLY")
                self.assertIn("NOT RUN", sc_status.json()["live_verification_status"])

    def test_m2_terminal_states_exception_mapping_and_human_review_completion_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            with EarthTraceFoundation(
                root / "phase6_m2.sqlite3",
                reviewer_authenticator=lambda identity: identity == "verified-reviewer",
            ) as foundation:
                app = create_app(foundation)
                client = TestClient(app)

                def _create(title: str) -> str:
                    resp = client.post(
                        "/investigations",
                        json={
                            "scope": {
                                "title": title,
                                "description": "M-2 lifecycle and error mapping checks.",
                                "area_of_interest": _aoi().model_dump(),
                            },
                            "created_by": "m2-tester",
                        },
                    )
                    self.assertEqual(resp.status_code, 201)
                    return resp.json()["investigation_id"]

                # 1) CANCELLED and FAILED reject POST /run with HTTP 409
                cancelled_id = _create("Cancelled Terminal Case")
                self.assertEqual(
                    client.post(
                        f"/investigations/{cancelled_id}/cancel",
                        json={"actor": "m2-tester", "reason": "Stop early"},
                    ).status_code,
                    200,
                )
                run_cancelled = client.post(
                    f"/investigations/{cancelled_id}/run",
                    json={"start_date": "2024-01-01T00:00:00Z", "end_date": "2025-01-01T00:00:00Z"},
                )
                self.assertEqual(run_cancelled.status_code, 409)
                self.assertEqual(run_cancelled.json()["detail"]["code"], "INVESTIGATION.TERMINAL_STATE")

                failed_id = _create("Failed Terminal Case")
                snap_f = foundation.state.get(failed_id)
                foundation.state.transition(
                    InvestigationTransitionRequest(
                        investigation_id=snap_f.investigation.investigation_id,
                        expected_state=snap_f.investigation.status,
                        expected_version=snap_f.version,
                        next_state=InvestigationStatus.FAILED,
                        actor="system",
                        actor_type=AuditActorType.SYSTEM,
                        reason="Simulated terminal failure",
                    )
                )
                run_failed = client.post(
                    f"/investigations/{failed_id}/run",
                    json={"start_date": "2024-01-01T00:00:00Z", "end_date": "2025-01-01T00:00:00Z"},
                )
                self.assertEqual(run_failed.status_code, 409)
                self.assertEqual(run_failed.json()["detail"]["code"], "INVESTIGATION.TERMINAL_STATE")

                # 2) Expected exceptions in run_investigation map cleanly without tracebacks
                active_id = _create("Exception Mapping Case")
                run_payload = {"start_date": "2024-01-01T00:00:00Z", "end_date": "2025-01-01T00:00:00Z"}
                with patch.object(
                    InvestigationOrchestrator,
                    "run",
                    side_effect=WellknownError("WELLKNOWN.UPSTREAM_ERROR", "Registry unreachable"),
                ):
                    r502 = client.post(f"/investigations/{active_id}/run", json=run_payload)
                    self.assertEqual(r502.status_code, 502)
                    self.assertEqual(r502.json()["detail"]["code"], "WELLKNOWN.UPSTREAM_ERROR")

                with patch.object(
                    InvestigationOrchestrator,
                    "run",
                    side_effect=SecurityPolicyError("SECURITY.FORBIDDEN", "Tool denied", investigation_id=uuid4()),
                ):
                    r403 = client.post(f"/investigations/{active_id}/run", json=run_payload)
                    self.assertEqual(r403.status_code, 403)
                    self.assertEqual(r403.json()["detail"]["code"], "SECURITY.FORBIDDEN")

                with patch.object(
                    InvestigationOrchestrator,
                    "run",
                    side_effect=InvestigationStateError(
                        "INVESTIGATION.INVALID_TRANSITION",
                        "Conflict",
                        investigation_id=uuid4(),
                    ),
                ):
                    r409 = client.post(f"/investigations/{active_id}/run", json=run_payload)
                    self.assertEqual(r409.status_code, 409)
                    self.assertEqual(r409.json()["detail"]["code"], "INVESTIGATION.INVALID_TRANSITION")

                with patch.object(
                    InvestigationOrchestrator,
                    "run",
                    side_effect=ReliabilityError(
                        "RELIABILITY.TIMEOUT",
                        "Timed out",
                        category=FailureCategory.TIMEOUT,
                        retryable=True,
                        component="orchestrator",
                    ),
                ):
                    r503 = client.post(f"/investigations/{active_id}/run", json=run_payload)
                    self.assertEqual(r503.status_code, 503)

                # 3) submit_human_review pre-checks complete_investigation before persisting HUMAN evidence
                # 3a) Wrong state (CREATED) with complete_investigation=True -> 409 and 0 HUMAN rows
                wrong_state_rev = client.post(
                    f"/investigations/{active_id}/human-review",
                    json={
                        "reviewer_identity": "verified-reviewer",
                        "decision": "APPROVED",
                        "complete_investigation": True,
                    },
                )
                self.assertEqual(wrong_state_rev.status_code, 409)
                self.assertEqual(
                    client.get(f"/investigations/{active_id}/evidence", params={"evidence_type": "HUMAN"}).json()["count"],
                    0,
                )

                # Advance to AWAITING_HUMAN_REVIEW cleanly
                for nxt in (
                    InvestigationStatus.PLANNED,
                    InvestigationStatus.EXECUTING,
                    InvestigationStatus.VERIFYING,
                    InvestigationStatus.AUDITING,
                    InvestigationStatus.AWAITING_HUMAN_REVIEW,
                ):
                    s = foundation.state.get(active_id)
                    foundation.state.transition(
                        InvestigationTransitionRequest(
                            investigation_id=s.investigation.investigation_id,
                            expected_state=s.investigation.status,
                            expected_version=s.version,
                            next_state=nxt,
                            actor="workflow",
                            actor_type=AuditActorType.SERVICE,
                            reason="Advance to review gate",
                        )
                    )

                # 3b) REJECTED decision with complete_investigation=True -> 409 and 0 HUMAN rows
                rejected_complete = client.post(
                    f"/investigations/{active_id}/human-review",
                    json={
                        "reviewer_identity": "verified-reviewer",
                        "decision": "REJECTED",
                        "complete_investigation": True,
                    },
                )
                self.assertEqual(rejected_complete.status_code, 409)
                self.assertEqual(
                    rejected_complete.json()["detail"]["code"],
                    "INVESTIGATION.COMPLETION_REQUIRES_APPROVAL",
                )
                self.assertEqual(
                    client.get(f"/investigations/{active_id}/evidence", params={"evidence_type": "HUMAN"}).json()["count"],
                    0,
                )

                # 3c) Unresolved CONFLICT evidence referenced with complete_investigation=True -> 422 and 0 HUMAN rows
                conflict_rec = foundation.ledger.append(
                    EvidenceRecord(
                        investigation_id=foundation.state.get(active_id).investigation.investigation_id,
                        evidence_type=EvidenceType.CONFLICT,
                        provenance=SourceProvenance(
                            source="auditor",
                            source_file_reference="audit://conflict",
                            retrieval_timestamp=datetime.now(timezone.utc),
                        ),
                        observation_or_exact_text="Unresolved objection",
                        verification_status=EvidenceVerificationStatus.CONTRADICTED,
                    )
                )
                conflict_complete = client.post(
                    f"/investigations/{active_id}/human-review",
                    json={
                        "reviewer_identity": "verified-reviewer",
                        "decision": "APPROVED",
                        "related_evidence_ids": [str(conflict_rec.evidence_id)],
                        "complete_investigation": True,
                    },
                )
                self.assertEqual(conflict_complete.status_code, 422)
                self.assertEqual(conflict_complete.json()["detail"]["code"], "VALIDATION.FAILED")
                self.assertEqual(
                    client.get(f"/investigations/{active_id}/evidence", params={"evidence_type": "HUMAN"}).json()["count"],
                    0,
                )

                # 3d) Nonexistent validation_evidence_id -> 422 and 0 HUMAN rows
                bad_val = client.post(
                    f"/investigations/{active_id}/human-review",
                    json={
                        "reviewer_identity": "verified-reviewer",
                        "decision": "APPROVED",
                        "complete_investigation": True,
                        "validation_evidence_id": str(uuid4()),
                    },
                )
                self.assertEqual(bad_val.status_code, 422)
                self.assertEqual(
                    client.get(f"/investigations/{active_id}/evidence", params={"evidence_type": "HUMAN"}).json()["count"],
                    0,
                )

                # 3e) EvidencePolicyValidationError maps explicitly to 422
                with patch.object(
                    foundation.validator,
                    "validate_and_record",
                    side_effect=EvidencePolicyValidationError("Simulated validator persistence error"),
                ):
                    val_err_resp = client.post(
                        f"/investigations/{active_id}/human-review",
                        json={
                            "reviewer_identity": "verified-reviewer",
                            "decision": "APPROVED",
                            "complete_investigation": True,
                        },
                    )
                    self.assertEqual(val_err_resp.status_code, 422)
                    self.assertEqual(val_err_resp.json()["detail"]["code"], "VALIDATION.PERSISTENCE_FAILED")
                    self.assertEqual(
                        foundation.state.get(active_id).investigation.status,
                        InvestigationStatus.AWAITING_HUMAN_REVIEW,
                    )

    def test_authoritative_provenance_resolution_manipulation_rejection_and_cancel_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            with EarthTraceFoundation(
                root / "phase6_prov.sqlite3",
                reviewer_authenticator=lambda identity: identity == "verified-reviewer",
            ) as foundation:
                app = create_app(foundation)
                client = TestClient(app)

                # 1) Backend defaults to REAL only when EarthSearchProvider + CogAssetRetriever are wired,
                #    and rejects client REAL override when a non-real provider is configured.
                class MockNonRealProvider:
                    def search(self, _req):
                        return ()

                    def close(self):
                        return None

                non_real_orch = InvestigationOrchestrator(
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
                        data_directory=root / "runs",
                        provider_factory=MockNonRealProvider,
                    )
                )
                non_real_client = TestClient(create_app(foundation, orchestrator=non_real_orch))

                inv_resp = client.post(
                    "/investigations",
                    json={
                        "scope": {
                            "title": "Authoritative Provenance Verification",
                            "description": "Verify backend provenance states and cancellation persistence.",
                            "area_of_interest": _aoi().model_dump(),
                        },
                        "created_by": "prov-tester",
                    },
                )
                self.assertEqual(inv_resp.status_code, 201)
                inv_id = inv_resp.json()["investigation_id"]
                inv_uuid = foundation.state.get(inv_id).investigation.investigation_id

                # Missing evidence -> UNAVAILABLE (never SYNTHETIC or REAL)
                empty_prov = client.get(f"/investigations/{inv_id}/provenance")
                self.assertEqual(empty_prov.status_code, 200)
                self.assertEqual(empty_prov.json()["status"], "UNAVAILABLE")
                listed_empty = client.get("/investigations", params={"search": "Authoritative Provenance"})
                self.assertIsNone(listed_empty.json()["items"][0]["data_designation"])
                self.assertEqual(listed_empty.json()["items"][0]["provenance"]["status"], "UNAVAILABLE")

                # Attempted client manipulation to force REAL on non-real provider -> 403
                override_attempt = non_real_client.post(
                    f"/investigations/{inv_id}/run",
                    json={
                        "start_date": "2024-01-01T00:00:00Z",
                        "end_date": "2025-01-01T00:00:00Z",
                        "data_designation": "REAL",
                    },
                )
                self.assertEqual(override_attempt.status_code, 403)
                self.assertEqual(override_attempt.json()["detail"]["code"], "PROVENANCE.CLIENT_OVERRIDE_FORBIDDEN")

                # 2) Authoritative provenance resolution across REAL, SYNTHETIC, UNKNOWN, UNAVAILABLE, CONFLICTING
                now = datetime.now(timezone.utc)
                ts1 = (now - timedelta(days=200)).replace(microsecond=0)
                ts2 = (now - timedelta(days=10)).replace(microsecond=0)

                def _authentic_real_obs(pid: str, acq_dt: datetime, sha_prefix: str) -> tuple[EvidenceRecord, list[str]]:
                    red_href = f"https://{TRUSTED_ASSET_HOST}/sentinel-s2-l2a-cogs/43/P/GQ/2024/3/{pid}/B04.tif"
                    nir_href = f"https://{TRUSTED_ASSET_HOST}/sentinel-s2-l2a-cogs/43/P/GQ/2024/3/{pid}/B08.tif"
                    scl_href = f"https://{TRUSTED_ASSET_HOST}/sentinel-s2-l2a-cogs/43/P/GQ/2024/3/{pid}/SCL.tif"
                    digests = [f"{sha_prefix}1" * 32, f"{sha_prefix}2" * 32, f"{sha_prefix}3" * 32]
                    rec = EvidenceRecord(
                        investigation_id=inv_uuid,
                        evidence_type=EvidenceType.OBS,
                        provenance=SourceProvenance(
                            source=EARTH_SEARCH_PROVIDER,
                            source_url=red_href,
                            retrieval_timestamp=now,
                            relevant_observation_date=acq_dt,
                        ),
                        observation_or_exact_text=f"Real Sentinel-2 scene {pid}",
                        structured_result={
                            "data_designation": "REAL",
                            "provider": EARTH_SEARCH_PROVIDER,
                            "collection": SENTINEL_COLLECTION,
                            "product_id": pid,
                            "acquired_at": acq_dt.isoformat(),
                            "stac_provenance": {
                                "stac_endpoint": TRUSTED_STAC_ENDPOINT,
                                "stac_item_id": pid,
                                "stac_collection": SENTINEL_COLLECTION,
                                "stac_datetime": acq_dt.isoformat(),
                                "stac_asset_hrefs": {"red": red_href, "nir": nir_href, "scl": scl_href},
                            },
                            "retrieved_assets": [
                                {
                                    "band": "red",
                                    "asset_href": red_href,
                                    "sha256": digests[0],
                                    "byte_size": 1024,
                                    "path": "",
                                    "retrieved_at": now.isoformat(),
                                },
                                {
                                    "band": "nir",
                                    "asset_href": nir_href,
                                    "sha256": digests[1],
                                    "byte_size": 1024,
                                    "path": "",
                                    "retrieved_at": now.isoformat(),
                                },
                                {
                                    "band": "scl",
                                    "asset_href": scl_href,
                                    "sha256": digests[2],
                                    "byte_size": 512,
                                    "path": "",
                                    "retrieved_at": now.isoformat(),
                                },
                            ],
                        },
                        verification_status=EvidenceVerificationStatus.UNVERIFIED,
                    )
                    return rec, digests

                obs1_real, d1 = _authentic_real_obs("S2A_1", ts1, "a")
                obs2_real, d2 = _authentic_real_obs("S2B_2", ts2, "b")
                analysis_real = SatelliteAnalysisResult(
                    investigation_id=inv_uuid,
                    data_designation=DataDesignation.REAL,
                    provider=EARTH_SEARCH_PROVIDER,
                    collection=SENTINEL_COLLECTION,
                    observation_ids=(obs1_real.evidence_id, obs2_real.evidence_id),
                    product_ids=("S2A_1", "S2B_2"),
                    acquisition_dates=(ts1, ts2),
                    area_of_interest=_aoi(),
                    raster=SatelliteRasterMetadata(
                        crs="EPSG:32643",
                        width=4,
                        height=4,
                        resolution_x_m=10.0,
                        resolution_y_m=10.0,
                    ),
                    total_pixels=16,
                    aoi_pixels=16,
                    valid_pixels=16,
                    valid_pixel_fraction=1.0,
                    minimum_valid_pixel_fraction=0.5,
                    excluded_pixels=0,
                    potentially_changed_pixels=2,
                    potential_change_area_m2=200.0,
                    percent_valid_area_affected=12.5,
                    ndvi_change_threshold=0.2,
                    cloud_mask_status=CloudMaskStatus.APPLIED,
                    cloud_masked_pixels=0,
                    scene_cloud_cover_percent=(5.0, 4.0),
                    limitations=("Potential vegetation change only.",),
                    input_sha256=tuple(d1 + d2),
                    output_sha256="0" * 64,
                    processing_parameters={"threshold": 0.2},
                    dependency_versions={"numpy": "2.0.0"},
                    execution_environment="test",
                    created_at=now,
                )
                calc_real = EvidenceRecord(
                    investigation_id=inv_uuid,
                    evidence_type=EvidenceType.CALC,
                    provenance=SourceProvenance(
                        source="EarthTrace Change Detection",
                        source_file_reference="calc_real.json",
                        retrieval_timestamp=now,
                        relevant_observation_date=ts2,
                    ),
                    observation_or_exact_text="Real NDVI calc",
                    structured_result=analysis_real.model_dump(mode="json"),
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                    related_evidence_ids=(obs1_real.evidence_id, obs2_real.evidence_id),
                    relationships=(
                        EvidenceRelationship(
                            related_evidence_id=obs1_real.evidence_id,
                            relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                        ),
                        EvidenceRelationship(
                            related_evidence_id=obs2_real.evidence_id,
                            relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                        ),
                    ),
                )
                resolved_real = resolve_investigation_provenance((obs1_real, obs2_real, calc_real))
                self.assertEqual(resolved_real.status, AuthoritativeProvenanceStatus.REAL)
                self.assertTrue(resolved_real.url_safety_verified)
                self.assertTrue(resolved_real.provider_identity_verified)
                self.assertTrue(resolved_real.metadata_consistency_verified)
                self.assertTrue(resolved_real.asset_retrieval_verified)
                self.assertTrue(resolved_real.sha256_integrity_verified)
                self.assertFalse(resolved_real.cryptographic_signature_verified)

                # Non-satellite Wellknown availability OBS records must not downgrade REAL satellite provenance,
                # nor pollute satellite acquisition_dates; Wellknown-only returns UNAVAILABLE.
                wk_probe_dt = (now - timedelta(days=1)).replace(microsecond=0)
                wellknown_obs = EvidenceRecord(
                    investigation_id=inv_uuid,
                    evidence_type=EvidenceType.OBS,
                    provenance=SourceProvenance(
                        source="Wellknown Network Availability Index",
                        source_url="https://wellknown.network/api/v1/agents/env-docs-mcp/status",
                        retrieval_timestamp=now,
                        relevant_observation_date=wk_probe_dt,
                    ),
                    observation_or_exact_text="Observed Wellknown status live",
                    structured_result={
                        "declared": {"name": "Env Docs MCP"},
                        "derived": {"capabilities": ["env.search"]},
                        "observed": {"status": "live"},
                        "trust_verified": False,
                    },
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                )
                resolved_with_wk = resolve_investigation_provenance((wellknown_obs, obs1_real, obs2_real, calc_real))
                self.assertEqual(resolved_with_wk.status, AuthoritativeProvenanceStatus.REAL)
                self.assertNotIn(wk_probe_dt.isoformat(), resolved_with_wk.acquisition_dates)
                self.assertEqual(
                    resolve_investigation_provenance((wellknown_obs,)).status,
                    AuthoritativeProvenanceStatus.UNAVAILABLE,
                )

                # Unrelated non-satellite OBS without designation preserves conservative UNKNOWN behavior even with REAL
                unrelated_obs = EvidenceRecord(
                    investigation_id=inv_uuid,
                    evidence_type=EvidenceType.OBS,
                    provenance=SourceProvenance(
                        source="External Field Note",
                        source_url="https://example.org/notes/1",
                        retrieval_timestamp=now,
                        relevant_observation_date=now,
                    ),
                    observation_or_exact_text="Unrelated observation missing designation",
                    structured_result={"note": "boundary photo"},
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                )
                self.assertEqual(
                    resolve_investigation_provenance((unrelated_obs, obs1_real, obs2_real, calc_real)).status,
                    AuthoritativeProvenanceStatus.UNKNOWN,
                )

                # Malformed Wellknown URLs (wrong scheme, wrong path, query, traversal) stay conservative UNKNOWN
                for bad_wk_url in (
                    "http://wellknown.network/api/v1/agents/env-docs-mcp/status",
                    "https://evil-wellknown.network/api/v1/agents/env-docs-mcp/status",
                    "https://wellknown.network/api/v1/agents/env-docs-mcp",
                    "https://wellknown.network/api/v1/agents/env-docs-mcp/status?spoof=1",
                    "https://wellknown.network/api/v1/agents/../other/status",
                ):
                    bad_wk = wellknown_obs.model_copy(
                        update={
                            "provenance": SourceProvenance(
                                source="Wellknown Network Availability Index",
                                source_url=bad_wk_url,
                                retrieval_timestamp=now,
                                relevant_observation_date=wk_probe_dt,
                            )
                        }
                    )
                    self.assertEqual(
                        resolve_investigation_provenance((bad_wk, obs1_real, obs2_real, calc_real)).status,
                        AuthoritativeProvenanceStatus.UNKNOWN,
                    )

                # Incomplete Wellknown structured fields stay conservative UNKNOWN
                incomplete_wk = wellknown_obs.model_copy(
                    update={"structured_result": {"declared": {"name": "Env Docs MCP"}, "derived": {}}}
                )
                self.assertEqual(
                    resolve_investigation_provenance((incomplete_wk, obs1_real, obs2_real, calc_real)).status,
                    AuthoritativeProvenanceStatus.UNKNOWN,
                )

                # Wellknown record carrying satellite metadata in structured_result or method_and_parameters is NOT excluded
                wk_with_sat_sr = wellknown_obs.model_copy(
                    update={
                        "structured_result": {
                            **wellknown_obs.structured_result,
                            "data_designation": "REAL",
                            "product_id": "S2A_SPOOFED",
                        }
                    }
                )
                self.assertEqual(
                    resolve_investigation_provenance((wk_with_sat_sr, obs1_real, obs2_real, calc_real)).status,
                    AuthoritativeProvenanceStatus.UNKNOWN,
                )
                wk_with_sat_mp = wellknown_obs.model_copy(
                    update={"method_and_parameters": {"stac_provenance": {"stac_item_id": "S2A_SPOOFED"}}}
                )
                self.assertEqual(
                    resolve_investigation_provenance((wk_with_sat_mp, obs1_real, obs2_real, calc_real)).status,
                    AuthoritativeProvenanceStatus.UNKNOWN,
                )

                # Missing provenance tag on OBS -> UNKNOWN (never REAL or SYNTHETIC)
                obs_missing_prov = EvidenceRecord(
                    investigation_id=inv_uuid,
                    evidence_type=EvidenceType.OBS,
                    provenance=SourceProvenance(
                        source="Unverified Local Source",
                        source_file_reference="local://obs.json",
                        retrieval_timestamp=now,
                    ),
                    observation_or_exact_text="Observation missing designation",
                    structured_result={"product_id": "UNVERIFIED_1"},
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                )
                self.assertEqual(
                    resolve_investigation_provenance((obs_missing_prov,)).status,
                    AuthoritativeProvenanceStatus.UNKNOWN,
                )

                # OBS claiming REAL with local non-HTTPS file ref -> UNKNOWN (never REAL)
                obs_fake_real = EvidenceRecord(
                    investigation_id=inv_uuid,
                    evidence_type=EvidenceType.OBS,
                    provenance=SourceProvenance(
                        source="Fake Source",
                        source_url="http://localhost:9000/fake.tif",
                        retrieval_timestamp=now,
                        relevant_observation_date=now,
                    ),
                    observation_or_exact_text="Spoofed local URL",
                    structured_result={"data_designation": "REAL", "product_id": "FAKE_1"},
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                )
                self.assertEqual(
                    resolve_investigation_provenance((obs_fake_real,)).status,
                    AuthoritativeProvenanceStatus.UNKNOWN,
                )

                # Conflicting provenance (SYNTHETIC OBS + REAL CALC) -> CONFLICTING
                obs_synth = EvidenceRecord(
                    investigation_id=inv_uuid,
                    evidence_type=EvidenceType.OBS,
                    provenance=SourceProvenance(
                        source="Synthetic Fixture",
                        source_file_reference="synthetic://obs",
                        retrieval_timestamp=now,
                        relevant_observation_date=now - timedelta(days=200),
                    ),
                    observation_or_exact_text="Synthetic scene",
                    structured_result={"data_designation": "SYNTHETIC", "product_id": "SYNTH_1"},
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                )
                report_rec = EvidenceRecord(
                    investigation_id=inv_uuid,
                    evidence_type=EvidenceType.TOOL,
                    provenance=SourceProvenance(
                        source="Report Planner",
                        source_file_reference="report://1",
                        retrieval_timestamp=now,
                    ),
                    observation_or_exact_text="Report generated",
                    structured_result={"report_id": str(uuid4()), "sections": {"executive_summary": "Summary"}},
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                )
                foundation.ledger.append_bundle((obs1_real, obs2_real, calc_real, report_rec))
                prov_res = client.get(f"/investigations/{inv_id}/provenance").json()
                self.assertEqual(prov_res["status"], "REAL")
                self.assertTrue(prov_res["sha256_integrity_verified"])
                self.assertFalse(prov_res["cryptographic_signature_verified"])
                self.assertEqual(
                    client.get(f"/investigations/{inv_id}/observations").json()["provenance"]["status"],
                    "REAL",
                )
                self.assertEqual(
                    client.get(f"/investigations/{inv_id}/changes").json()["provenance"]["status"],
                    "REAL",
                )
                self.assertEqual(
                    client.get(f"/investigations/{inv_id}/report").json()["provenance"]["status"],
                    "REAL",
                )
                self.assertEqual(
                    client.get("/investigations", params={"search": "Authoritative Provenance"}).json()["items"][0]["provenance"]["status"],
                    "REAL",
                )
                self.assertEqual(
                    client.get(f"/investigations/{inv_id}/evidence").json()["records"][0]["structured_result"]["data_designation"],
                    "REAL",
                )
                foundation.ledger.append(obs_synth)
                self.assertEqual(
                    client.get(f"/investigations/{inv_id}/provenance").json()["status"],
                    "CONFLICTING",
                )
                self.assertEqual(
                    client.get(f"/investigations/{inv_id}/observations").json()["provenance"]["status"],
                    "CONFLICTING",
                )
                self.assertEqual(
                    client.get(f"/investigations/{inv_id}/changes").json()["provenance"]["status"],
                    "CONFLICTING",
                )
                self.assertEqual(
                    client.get(f"/investigations/{inv_id}/report").json()["provenance"]["status"],
                    "CONFLICTING",
                )
                self.assertEqual(
                    client.get("/investigations", params={"search": "Authoritative Provenance"}).json()["items"][0]["provenance"]["status"],
                    "CONFLICTING",
                )
                self.assertIsNone(
                    client.get("/investigations", params={"search": "Authoritative Provenance"}).json()["items"][0]["data_designation"]
                )

                # 3) Empty/whitespace cancellation reason is rejected (422), valid reason persists everywhere
                blank_cancel = client.post(
                    f"/investigations/{inv_id}/cancel",
                    json={"actor": "prov-tester", "reason": "   "},
                )
                self.assertEqual(blank_cancel.status_code, 422)

                good_cancel = client.post(
                    f"/investigations/{inv_id}/cancel",
                    json={"actor": "prov-tester", "reason": "  AOI superseded by field survey  "},
                )
                self.assertEqual(good_cancel.status_code, 200)
                snap_json = good_cancel.json()
                self.assertEqual(snap_json["investigation"]["status"], "CANCELLED")
                cancel_tr = [t for t in snap_json["transition_history"] if t["next_state"] == "CANCELLED"]
                self.assertEqual(len(cancel_tr), 1)
                self.assertEqual(cancel_tr[0]["reason"], "AOI superseded by field survey")
                prog_json = client.get(f"/investigations/{inv_id}/progress").json()
                self.assertEqual(
                    prog_json["checkpoint"]["cancellation_reason"],
                    "AOI superseded by field survey",
                )
                audit_events = client.get(f"/investigations/{inv_id}/audit").json()["events"]
                self.assertTrue(
                    any(
                        e["event_type"] == "STATE_TRANSITION"
                        and e["details"].get("next_state") == "CANCELLED"
                        and e["details"].get("reason") == "AOI superseded by field survey"
                        for e in audit_events
                    )
                )

    def test_provenance_adversarial_manipulation_cases(self) -> None:
        now = datetime.now(timezone.utc)
        ts = (now - timedelta(days=30)).replace(microsecond=0)
        inv_id = uuid4()

        def make_obs(
            *,
            source: str = EARTH_SEARCH_PROVIDER,
            collection: str = SENTINEL_COLLECTION,
            source_url: str | None = None,
            product_id: str | None = "S2A_MSIL2A_20240301",
            acq_obs: datetime | None = ts,
            acq_sr: datetime | None = ts,
            stac_endpoint: str | None = TRUSTED_STAC_ENDPOINT,
            stac_item_id: str | None = "S2A_MSIL2A_20240301",
            stac_collection: str | None = SENTINEL_COLLECTION,
            stac_datetime: datetime | None = ts,
            stac_asset_hrefs: dict[str, str] | None = None,
            retrieved_assets: list[dict[str, object]] | None = None,
            designation: str | None = "REAL",
        ) -> EvidenceRecord:
            pid = stac_item_id or product_id or "S2A_MSIL2A_20240301"
            red_href = f"https://{TRUSTED_ASSET_HOST}/sentinel-s2-l2a-cogs/43/P/GQ/2024/3/{pid}/B04.tif"
            nir_href = f"https://{TRUSTED_ASSET_HOST}/sentinel-s2-l2a-cogs/43/P/GQ/2024/3/{pid}/B08.tif"
            if source_url is None:
                source_url = red_href
            if stac_asset_hrefs is None:
                stac_asset_hrefs = {"red": red_href, "nir": nir_href}
            if retrieved_assets is None:
                retrieved_assets = [
                    {
                        "band": "red",
                        "asset_href": red_href,
                        "sha256": "a" * 64,
                        "byte_size": 512,
                        "path": "",
                        "retrieved_at": now.isoformat(),
                    },
                    {
                        "band": "nir",
                        "asset_href": nir_href,
                        "sha256": "b" * 64,
                        "byte_size": 512,
                        "path": "",
                        "retrieved_at": now.isoformat(),
                    },
                ]
            sr: dict[str, object] = {
                "provider": source,
                "collection": collection,
                "stac_provenance": {
                    "stac_endpoint": stac_endpoint,
                    "stac_item_id": stac_item_id,
                    "stac_collection": stac_collection,
                    "stac_datetime": stac_datetime.isoformat() if stac_datetime else None,
                    "stac_asset_hrefs": stac_asset_hrefs,
                },
                "retrieved_assets": retrieved_assets,
            }
            if designation is not None:
                sr["data_designation"] = designation
            if product_id is not None:
                sr["product_id"] = product_id
            if acq_sr is not None:
                sr["acquired_at"] = acq_sr.isoformat()
            return EvidenceRecord(
                investigation_id=inv_id,
                evidence_type=EvidenceType.OBS,
                provenance=SourceProvenance(
                    source=source,
                    source_url=source_url,
                    retrieval_timestamp=now,
                    relevant_observation_date=acq_obs,
                ),
                observation_or_exact_text="Adversarial provenance observation",
                structured_result=sr,
                verification_status=EvidenceVerificationStatus.UNVERIFIED,
            )

        # 1. Arbitrary public HTTPS URL with fabricated product ID -> UNKNOWN (URL safe, not provider verified)
        s1 = resolve_investigation_provenance(
            (make_obs(source_url="https://example.com/fabricated/B04.tif", product_id="FABRICATED_ID"),)
        )
        self.assertEqual(s1.status, AuthoritativeProvenanceStatus.UNKNOWN)
        self.assertTrue(s1.url_safety_verified)
        self.assertFalse(s1.provider_identity_verified)

        # 2. Trusted-provider URL with unrelated STAC item ID -> CONFLICTING
        s2 = resolve_investigation_provenance((make_obs(product_id="S2A_CLAIMED", stac_item_id="S2A_DIFFERENT"),))
        self.assertEqual(s2.status, AuthoritativeProvenanceStatus.CONFLICTING)
        self.assertFalse(s2.metadata_consistency_verified)

        # 3. Correct product ID with fabricated timestamp -> CONFLICTING
        s3 = resolve_investigation_provenance((make_obs(stac_datetime=ts - timedelta(days=5)),))
        self.assertEqual(s3.status, AuthoritativeProvenanceStatus.CONFLICTING)
        self.assertFalse(s3.metadata_consistency_verified)

        # 4. Missing acquisition timestamps -> UNKNOWN
        s4 = resolve_investigation_provenance((make_obs(acq_obs=None, acq_sr=None, stac_datetime=None),))
        self.assertEqual(s4.status, AuthoritativeProvenanceStatus.UNKNOWN)
        self.assertFalse(s4.metadata_consistency_verified)

        # 5. Missing asset references -> UNKNOWN
        s5 = resolve_investigation_provenance((make_obs(stac_asset_hrefs={}, retrieved_assets=[]),))
        self.assertEqual(s5.status, AuthoritativeProvenanceStatus.UNKNOWN)

        # 6. Asset retrieval failure -> MISSING only yields UNAVAILABLE; OBS without retrieved assets yields UNKNOWN
        missing_obs = EvidenceRecord(
            investigation_id=inv_id,
            evidence_type=EvidenceType.MISSING,
            provenance=SourceProvenance(
                source="EarthTrace Satellite Intelligence Agent",
                source_file_reference="satellite://retrieval_failed",
                retrieval_timestamp=now,
            ),
            observation_or_exact_text="Asset retrieval failed",
            structured_result={"error_code": "SATELLITE.RETRIEVAL_FAILED", "data_designation": "REAL"},
            verification_status=EvidenceVerificationStatus.UNVERIFIED,
        )
        self.assertEqual(resolve_investigation_provenance((missing_obs,)).status, AuthoritativeProvenanceStatus.UNAVAILABLE)
        self.assertEqual(resolve_investigation_provenance((make_obs(retrieved_assets=[]),)).status, AuthoritativeProvenanceStatus.UNKNOWN)

        # 7. Modified on-disk asset bytes (SHA-256 mismatch) -> CONFLICTING
        with tempfile.TemporaryDirectory() as tmpdir:
            tampered_path = Path(tmpdir) / "B04.tif"
            tampered_path.write_bytes(b"tampered-geotiff-bytes")
            red_href = f"https://{TRUSTED_ASSET_HOST}/sentinel-s2-l2a-cogs/43/P/GQ/2024/3/S2A_MSIL2A_20240301/B04.tif"
            nir_href = f"https://{TRUSTED_ASSET_HOST}/sentinel-s2-l2a-cogs/43/P/GQ/2024/3/S2A_MSIL2A_20240301/B08.tif"
            s7 = resolve_investigation_provenance(
                (
                    make_obs(
                        retrieved_assets=[
                            {
                                "band": "red",
                                "asset_href": red_href,
                                "sha256": "f" * 64,  # mismatches actual bytes
                                "byte_size": 22,
                                "path": str(tampered_path),
                                "retrieved_at": now.isoformat(),
                            },
                            {
                                "band": "nir",
                                "asset_href": nir_href,
                                "sha256": "e" * 64,
                                "byte_size": 512,
                                "path": "",
                                "retrieved_at": now.isoformat(),
                            },
                        ]
                    ),
                )
            )
            self.assertEqual(s7.status, AuthoritativeProvenanceStatus.CONFLICTING)
            self.assertFalse(s7.sha256_integrity_verified)

        # 8. Unrecognized provider -> UNKNOWN
        s8 = resolve_investigation_provenance((make_obs(source="Untrusted Imagery Vendor"),))
        self.assertEqual(s8.status, AuthoritativeProvenanceStatus.UNKNOWN)
        self.assertFalse(s8.provider_identity_verified)

        # 9. Conflicting source metadata (untrusted STAC href in asset list) -> CONFLICTING
        s9 = resolve_investigation_provenance(
            (
                make_obs(
                    stac_asset_hrefs={
                        "red": f"https://{TRUSTED_ASSET_HOST}/sentinel-s2-l2a-cogs/43/P/GQ/2024/3/S2A_MSIL2A_20240301/B04.tif",
                        "nir": "https://evil-mirror.example.net/B08.tif",
                    }
                ),
            )
        )
        self.assertEqual(s9.status, AuthoritativeProvenanceStatus.CONFLICTING)

        # 10. Explicit SYNTHETIC data -> SYNTHETIC
        s10 = resolve_investigation_provenance((make_obs(designation="SYNTHETIC", source="Synthetic Fixture"),))
        self.assertEqual(s10.status, AuthoritativeProvenanceStatus.SYNTHETIC)

        # 11. Incomplete/missing provenance (no stac_provenance) -> UNKNOWN (never silently SYNTHETIC)
        s11 = resolve_investigation_provenance(
            (
                EvidenceRecord(
                    investigation_id=inv_id,
                    evidence_type=EvidenceType.OBS,
                    provenance=SourceProvenance(
                        source=EARTH_SEARCH_PROVIDER,
                        source_url=f"https://{TRUSTED_ASSET_HOST}/sentinel-s2-l2a-cogs/x/B04.tif",
                        retrieval_timestamp=now,
                        relevant_observation_date=ts,
                    ),
                    observation_or_exact_text="Legacy bare REAL OBS without stac_provenance",
                    structured_result={"data_designation": "REAL", "product_id": "S2A_BARE"},
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                ),
            )
        )
        self.assertEqual(s11.status, AuthoritativeProvenanceStatus.UNKNOWN)
        self.assertNotEqual(s11.status, AuthoritativeProvenanceStatus.SYNTHETIC)

        # 12 & 13. Client attempts to override REAL designation or alter existing provenance via update APIs,
        # plus direct Agent 2 gate blocking untrusted provider from recording REAL OBS.
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            fixture = SyntheticRasterFixture(root / "synthetic")
            with EarthTraceFoundation(
                root / "prov_update_guard.sqlite3",
                reviewer_authenticator=lambda identity: identity == "verified-reviewer",
            ) as foundation:
                class FakeSpoofProvider:
                    def search(self, _req):
                        return (fixture.pair.earlier, fixture.pair.later)

                    def close(self):
                        return None

                class FakeSpoofRetriever:
                    def __init__(self, *, data_directory, **_kw):
                        self.data_directory = Path(data_directory)
                        self.assets = {
                            (str(a.observation.observation_id), a.band): a
                            for a in fixture.assets
                        }

                    def retrieve(self, obs, band, _req, *, run_id):
                        a = self.assets[(str(obs.observation_id), band)]
                        target = self.data_directory / run_id / str(obs.observation_id) / f"{band}.tif"
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(a.path, target)
                        return a.__class__(
                            observation=a.observation,
                            band=a.band,
                            retrieved_at=a.retrieved_at,
                            path=target,
                            sha256=a.sha256,
                            byte_size=target.stat().st_size,
                            crs=a.crs,
                            width=a.width,
                            height=a.height,
                            transform=a.transform,
                            nodata=a.nodata,
                            scales=a.scales,
                            offsets=a.offsets,
                        )

                    def close(self):
                        return None

                non_real_orch = InvestigationOrchestrator(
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
                        data_directory=root / "runs",
                        provider_factory=FakeSpoofProvider,
                        retriever_factory=FakeSpoofRetriever,
                    )
                )
                client = TestClient(create_app(foundation=foundation, orchestrator=non_real_orch))
                created = client.post(
                    "/investigations",
                    json={
                        "scope": {
                            "title": "Immutable Provenance Test",
                            "description": "Verify update/override isolation",
                            "area_of_interest": _aoi().model_dump(),
                        },
                        "created_by": "prov-tester",
                    },
                )
                self.assertEqual(created.status_code, 201)
                created_id = created.json()["investigation_id"]
                created_uuid = foundation.state.get(created_id).investigation.investigation_id

                # Agent 2 direct authenticity gate rejects untrusted provider when REAL requested
                sat_out = run_satellite_intelligence(
                    SatelliteIntelligenceInput(
                        search_request=SatelliteSearchRequest(
                            investigation_id=created_uuid,
                            area_of_interest=_aoi(),
                            start_date=fixture.pair.earlier.acquired_at - timedelta(days=1),
                            end_date=fixture.pair.later.acquired_at + timedelta(days=1),
                        ),
                        data_designation=DataDesignation.REAL,
                    ),
                    non_real_orch._context,
                )
                self.assertEqual(sat_out.observation_evidence_ids, ())
                self.assertEqual(len(sat_out.missing_evidence_ids), 1)
                self.assertEqual(len(sat_out.envelope.errors), 1)
                self.assertEqual(sat_out.envelope.errors[0].stable_code, "SATELLITE.PROVENANCE_INVALID")
                ok_direct, _reason = validate_real_observation_authenticity(
                    fixture.pair.earlier,
                    fixture.assets[:3],
                )
                self.assertFalse(ok_direct)
                # Ensure no spoofed REAL OBS slipped into ledger
                obs_in_ledger = [
                    r for r in foundation.ledger.list_for_investigation(created_uuid)
                    if r.evidence_type == EvidenceType.OBS
                ]
                self.assertEqual(obs_in_ledger, [])

                before_obs = make_obs().model_copy(update={"investigation_id": created_uuid})
                foundation.ledger.append(before_obs)
                self.assertEqual(client.get(f"/investigations/{created_id}/provenance").json()["status"], "REAL")

                # Client override attempt on /run fails cleanly with 403 and preserves history
                override_res = client.post(
                    f"/investigations/{created_id}/run",
                    json={
                        "start_date": "2024-01-01T00:00:00Z",
                        "end_date": "2025-01-01T00:00:00Z",
                        "data_designation": "REAL",
                    },
                )
                self.assertEqual(override_res.status_code, 403)
                # Investigation update APIs (PATCH/PUT) are disallowed -> 405
                self.assertEqual(
                    client.patch(f"/investigations/{created_id}", json={"data_designation": "REAL"}).status_code,
                    405,
                )
                self.assertEqual(
                    client.put(f"/investigations/{created_id}", json={"provenance": {"status": "REAL"}}).status_code,
                    405,
                )
                # Creation endpoint strictly forbids unmodeled provenance/designation fields -> 422
                extra_create = client.post(
                    "/investigations",
                    json={
                        "scope": {
                            "title": "Extra Field Spoof",
                            "description": "Should reject provenance override",
                            "area_of_interest": _aoi().model_dump(),
                        },
                        "created_by": "prov-tester",
                        "data_designation": "REAL",
                    },
                )
                self.assertEqual(extra_create.status_code, 422)
                # Historical OBS record remains untouched
                obs_after = [
                    r for r in foundation.ledger.list_for_investigation(created_uuid)
                    if r.evidence_type == EvidenceType.OBS
                ]
                self.assertEqual(len(obs_after), 1)
                self.assertEqual(obs_after[0].evidence_id, before_obs.evidence_id)


if __name__ == "__main__":
    unittest.main()
