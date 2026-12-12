"""Zero-credit offline and opt-in live tests for Phase 5 Sandcovery integration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx

from pydantic import ValidationError

from agents.base import AgentExecutionContext
from agents.investigation_orchestrator import InvestigationOrchestrator
from api.app import create_app
from satellite.remote_manifest_workload import (
    ManifestWorkloadError,
    canonical_json_bytes,
    evaluate_manifest_bytes,
)
from satellite.remote_workload import (
    RemoteWorkloadExecutionError,
    SandcoveryRemoteWorkloadService,
    compare_local_and_remote_results,
)
from satellite.sandcovery_runner import (
    SandcoveryAPIError,
    SandcoveryError,
    SandcoveryExecutionService,
    validate_sandbox_file_path,
)
from services.approval import ApprovalServiceError
from services.foundation import EarthTraceFoundation
from services.phase5_demo import run_phase5_demonstration
from services.reliability_supervisor import ReliabilityError
from services.security_policy_supervisor import SecurityPolicyError
from shared.contracts import (
    ApprovalDecision,
    AreaOfInterest,
    AuditActorType,
    AuditEventType,
    ClaimType,
    ComparisonOutcome,
    DataDesignation,
    EvidenceType,
    HumanReviewDecision,
    HumanReviewOutcome,
    InvestigationCreateInput,
    InvestigationScope,
    InvestigationStatus,
    InvestigationTransitionRequest,
    MaterialClaim,
    RemoteExecutionManifest,
    RemoteManifestItem,
    SandcoveryCapacityType,
    SandcoveryRemoteExecutionRequest,
    SandcoverySpendingPolicy,
    ValidationRequest,
)

LIVE_PHASE5_FLAG = "RUN_SANDCOVERY_PHASE5_LIVE_TESTS"
LIVE_SPEND_APPROVAL_FLAG = "RUN_SANDCOVERY_APPROVE_LIVE_SPEND"


def _live_sandcovery_phase5_skip_reason(env: dict[str, str]) -> str | None:
    if env.get(LIVE_PHASE5_FLAG) != "1":
        return f"Live Phase 5 Sandcovery test disabled; set {LIVE_PHASE5_FLAG}=1."
    if env.get(LIVE_SPEND_APPROVAL_FLAG) != "1":
        return f"Live Sandcovery spend requires {LIVE_SPEND_APPROVAL_FLAG}=1."
    if not env.get("SANDCOVERY_API_KEY", "").strip():
        return "SANDCOVERY_API_KEY is missing."
    return None


LIVE_SKIP_REASON = _live_sandcovery_phase5_skip_reason(os.environ)


def _new_investigation(foundation: EarthTraceFoundation):
    return foundation.create_investigation(
        InvestigationCreateInput(
            created_by="sandcovery-test-user",
            scope=InvestigationScope(
                title="Phase 5 Sandcovery Execution Test",
                description="Verify isolated remote execution, integrity hashes, cleanup, and comparison.",
                area_of_interest=AreaOfInterest(
                    geometry_type="BoundingBox",
                    coordinates=[77.58, 12.96, 77.59, 12.97],
                    coordinate_reference_system="EPSG:4326",
                ),
                requested_start_date=datetime(2025, 1, 1, tzinfo=timezone.utc),
                requested_end_date=datetime(2025, 12, 31, tzinfo=timezone.utc),
            ),
        )
    )


def _sample_manifest(investigation_id, *, designation=DataDesignation.SYNTHETIC) -> RemoteExecutionManifest:
    digest_a = hashlib.sha256(b"artifact-a").hexdigest()
    digest_b = hashlib.sha256(b"artifact-b").hexdigest()
    return RemoteExecutionManifest(
        investigation_id=investigation_id,
        data_designation=designation,
        threshold=0.2,
        items=(
            RemoteManifestItem(
                item_id="obs-1",
                evidence_type="OBS",
                sha256=digest_a,
                byte_size=10,
                metric_value=0.35,
                valid=True,
            ),
            RemoteManifestItem(
                item_id="obs-2",
                evidence_type="OBS",
                sha256=digest_b,
                byte_size=10,
                metric_value=0.10,
                valid=True,
            ),
        ),
    )


def _approve_request(foundation: EarthTraceFoundation, req: SandcoveryRemoteExecutionRequest) -> SandcoveryRemoteExecutionRequest:
    action = foundation.sandcovery.build_approval_action(req)
    approval = foundation.approvals.record_reviewer_decision(
        action=action,
        decision=ApprovalDecision.APPROVED,
        reviewer_identity="verified-reviewer",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
    )
    return req.model_copy(
        update={
            "approval_id": approval.approval_id,
            "action_id": action.action_id,
        }
    )


def _valid_free_estimate(slug: str = "ec2/2x4", provider: str = "ec2") -> dict[str, object]:
    return {
        "data": [
            {
                "provider": provider,
                "slug": slug,
                "capacity": ["free"],
                "hourly_micro_usd": 11727,
                "ttl_micro_usd": 587,
                "rate_card_version": "2026-12-03",
            }
        ]
    }


class SandcoveryRunnerAndWorkloadUnitTests(unittest.TestCase):
    def test_remote_path_traversal_and_size_limits_blocked(self) -> None:
        self.assertEqual(validate_sandbox_file_path("/workspace/manifest.json"), "/workspace/manifest.json")
        for bad_path in (
            "",
            "manifest.json",
            "/etc/passwd",
            "/workspace/../etc/passwd",
            "/workspace\\bad.json",
            "/workspace/ok\x00.json",
        ):
            with self.assertRaises(ValueError):
                validate_sandbox_file_path(bad_path)

        transport = httpx.MockTransport(lambda _r: httpx.Response(200, json={}))
        with SandcoveryExecutionService(api_key="test-key", transport=transport) as svc:
            with self.assertRaises(ValueError):
                svc.upload_file("sbx_1", "/workspace/a.bin", b"")
            with self.assertRaises(ValueError):
                svc.upload_file("sbx_1", "/workspace/a.bin", b"a" * 101, max_bytes=100)

    def test_file_transfer_endpoints_and_error_redaction(self) -> None:
        files: dict[str, bytes] = {}
        seen_headers: list[dict[str, str]] = []

        def respond(req: httpx.Request) -> httpx.Response:
            seen_headers.append(dict(req.headers))
            if req.method == "PUT" and req.url.path.endswith("/files/content"):
                path = req.url.params["path"]
                files[path] = req.content
                return httpx.Response(200, json={"path": path, "size_bytes": len(req.content)})
            if req.method == "GET" and req.url.path.endswith("/files"):
                return httpx.Response(
                    200,
                    json={
                        "path": "/workspace",
                        "entries": [
                            {
                                "name": "manifest.json",
                                "path": "/workspace/manifest.json",
                                "type": "file",
                                "size_bytes": len(files.get("/workspace/manifest.json", b"")),
                                "modified_at": "2026-12-12T10:00:00Z",
                            }
                        ],
                    },
                )
            if req.method == "GET" and req.url.path.endswith("/files/content"):
                return httpx.Response(200, content=files[req.url.params["path"]])
            if req.method == "DELETE" and req.url.path.endswith("/files/content"):
                files.pop(req.url.params["path"], None)
                return httpx.Response(200, json={})
            if req.method == "POST" and req.url.path.endswith("/estimates"):
                return httpx.Response(401, json={"error": "unauthorized", "message": "Invalid ak_secret_leak key"})
            return httpx.Response(404)

        with SandcoveryExecutionService(
            api_key="ak_secret_leak",
            transport=httpx.MockTransport(respond),
        ) as svc:
            svc.upload_file("sbx_1", "/workspace/manifest.json", b'{"a":1}')
            self.assertEqual(seen_headers[0]["content-length"], "7")
            listed = svc.list_files("sbx_1", "/workspace")
            self.assertEqual(listed[0]["size_bytes"], 7)
            self.assertEqual(svc.download_file("sbx_1", "/workspace/manifest.json"), b'{"a":1}')
            svc.delete_file("sbx_1", "/workspace/manifest.json")
            self.assertEqual(files, {})

            with self.assertRaises(SandcoveryAPIError) as auth_err:
                svc.estimate_cost()
            self.assertEqual(auth_err.exception.status_code, 401)
            self.assertNotIn("ak_secret_leak", str(auth_err.exception))
            self.assertIn("[REDACTED]", str(auth_err.exception))

    def test_invalid_manifest_rejected_deterministically(self) -> None:
        with self.assertRaises(ManifestWorkloadError):
            evaluate_manifest_bytes(b"{not-json")
        bad_manifest = json.dumps(
            {
                "manifest_version": "1.0",
                "run_id": "r1",
                "investigation_id": "i1",
                "data_designation": "SYNTHETIC",
                "threshold": -0.5,
                "items": [],
            }
        ).encode("utf-8")
        with self.assertRaises(ManifestWorkloadError):
            evaluate_manifest_bytes(bad_manifest)


class SandcoveryPhase5IntegrationTests(unittest.TestCase):
    def _runner_factory(self, handler, tmpdir: str):
        return lambda **kw: SandcoveryExecutionService(
            api_key="ak_test_key",
            transport=httpx.MockTransport(handler),
            execution_log_path=Path(tmpdir) / "sc.jsonl",
            poll_interval_seconds=0,
            **kw,
        )

    def test_exact_match_provenance_ec2_egress_note_and_duplicate_replay_prevention(self) -> None:
        workspace: dict[str, bytes] = {}

        def handler(req: httpx.Request) -> httpx.Response:
            p = req.url.path
            if req.method == "POST" and p.endswith("/estimates"):
                return httpx.Response(200, json=_valid_free_estimate())
            if req.method == "POST" and p.endswith("/sandboxes"):
                return httpx.Response(201, json={"id": "sbx_exact", "status": "running", "provider": "ec2", "slug": "ec2/2x4"})
            if req.method == "PUT" and p.endswith("/files/content"):
                workspace[req.url.params["path"]] = req.content
                return httpx.Response(200, json={"path": req.url.params["path"], "size_bytes": len(req.content)})
            if req.method == "GET" and p.endswith("/files"):
                return httpx.Response(
                    200,
                    json={
                        "path": "/workspace",
                        "entries": [
                            {"name": Path(k).name, "path": k, "type": "file", "size_bytes": len(v), "modified_at": "2026-12-12T10:00:00Z"}
                            for k, v in workspace.items()
                        ],
                    },
                )
            if req.method == "POST" and p.endswith("/exec"):
                env, out_bytes = evaluate_manifest_bytes(workspace["/workspace/manifest.json"])
                workspace["/workspace/output.json"] = out_bytes
                return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps(env), "stderr": "", "duration_ms": 95})
            if req.method == "GET" and p.endswith("/files/content"):
                return httpx.Response(200, content=workspace[req.url.params["path"]])
            if req.method == "DELETE" and p.endswith("/files/content"):
                workspace.pop(req.url.params["path"], None)
                return httpx.Response(200, json={})
            if req.method == "DELETE":
                return httpx.Response(200, json={"id": "sbx_exact", "status": "destroyed", "provider": "ec2", "slug": "ec2/2x4"})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            with EarthTraceFoundation(
                Path(tmpdir) / "db.sqlite3",
                reviewer_authenticator=lambda r: r == "verified-reviewer",
                sandcovery_runner_factory=self._runner_factory(handler, tmpdir),
            ) as foundation:
                inv = _new_investigation(foundation)
                req = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv.investigation_id,
                    manifest=_sample_manifest(inv.investigation_id, designation=DataDesignation.SYNTHETIC),
                    ttl_seconds=180,
                    idempotency_key="run-once",
                )
                # Unapproved request fails closed.
                with self.assertRaises(RemoteWorkloadExecutionError) as unapproved:
                    foundation.sandcovery.execute_and_compare(req, require_human_approval=True)
                self.assertEqual(unapproved.exception.error.code, "APPROVAL.REQUIRED")

                approved = _approve_request(foundation, req)
                report = foundation.sandcovery.execute_and_compare(approved, require_human_approval=True)
                self.assertEqual(report.comparison.outcome, ComparisonOutcome.EXACT_MATCH)
                self.assertTrue(report.comparison.output_hash_equal)
                self.assertFalse(report.is_geospatial_raster_analysis)
                self.assertEqual(report.cleanup_status, "succeeded")
                self.assertIn("allow_all", report.egress_policy)
                self.assertEqual(report.data_designation, DataDesignation.SYNTHETIC)
                self.assertIsNotNone(report.preflight)
                assert report.preflight is not None
                self.assertEqual(report.preflight.primary_capacity, SandcoveryCapacityType.FREE)
                self.assertEqual(report.cost_estimate_ttl_micro_usd, 587)

                # Replay of the consumed approval/action is blocked deterministically.
                with self.assertRaises(ApprovalServiceError) as replay_err:
                    foundation.sandcovery.execute_and_compare(approved, require_human_approval=True)
                self.assertEqual(replay_err.exception.error.code, "APPROVAL.REPLAY_BLOCKED")

    def test_deliberate_mismatch_and_hash_tampering_and_cleanup_failure_handling(self) -> None:
        # 1) Downloaded output hash mismatch rejected before comparison.
        workspace: dict[str, bytes] = {}

        def tampered_download_handler(req: httpx.Request) -> httpx.Response:
            p = req.url.path
            if req.method == "POST" and p.endswith("/estimates"):
                return httpx.Response(200, json=_valid_free_estimate())
            if req.method == "POST" and p.endswith("/sandboxes"):
                return httpx.Response(201, json={"id": "sbx_bad_hash", "status": "running", "provider": "ec2", "slug": "ec2/2x4"})
            if req.method == "PUT" and p.endswith("/files/content"):
                workspace[req.url.params["path"]] = req.content
                return httpx.Response(200, json={"path": req.url.params["path"]})
            if req.method == "GET" and p.endswith("/files"):
                return httpx.Response(200, json={"path": "/workspace", "entries": []})
            if req.method == "POST" and p.endswith("/exec"):
                env, _ = evaluate_manifest_bytes(workspace["/workspace/manifest.json"])
                return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps(env), "stderr": "", "duration_ms": 50})
            if req.method == "GET" and p.endswith("/files/content"):
                return httpx.Response(200, content=b'{"tampered":true}')
            if req.method == "DELETE" and p.endswith("/files/content"):
                return httpx.Response(200, json={})
            if req.method == "DELETE":
                # Also simulate sandbox destroy failure!
                return httpx.Response(500, json={"error": "internal", "message": "Cleanup failed"})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            with EarthTraceFoundation(
                ":memory:",
                reviewer_authenticator=lambda r: True,
                sandcovery_runner_factory=self._runner_factory(tampered_download_handler, tmpdir),
            ) as foundation:
                inv = _new_investigation(foundation)
                req = _approve_request(
                    foundation,
                    SandcoveryRemoteExecutionRequest(
                        investigation_id=inv.investigation_id,
                        manifest=_sample_manifest(inv.investigation_id),
                    ),
                )
                with self.assertRaises(ApprovalServiceError) as err:
                    foundation.sandcovery.execute_and_compare(req)
                self.assertEqual(err.exception.error.code, "APPROVAL.DISPATCH_FAILED")
                self.assertIsInstance(err.exception.__cause__, RemoteWorkloadExecutionError)
                self.assertEqual(err.exception.__cause__.error.code, "SANDCOVERY.OUTPUT_HASH_MISMATCH")

                # Verify honest cleanup failure was logged in FAILURE_AND_RECOVERY audit!
                audits = foundation.audit.list_for_investigation(inv.investigation_id)
                rec_events = [a for a in audits if a.event_type == AuditEventType.FAILURE_AND_RECOVERY]
                self.assertEqual(len(rec_events), 1)
                self.assertEqual(rec_events[0].details["cleanup_status"], "failed")

        # 2) Deliberate metric mismatch persists CONFLICT evidence and raises cleanly.
        workspace2: dict[str, bytes] = {}

        def mismatch_handler(req: httpx.Request) -> httpx.Response:
            p = req.url.path
            if req.method == "POST" and p.endswith("/estimates"):
                return httpx.Response(200, json=_valid_free_estimate())
            if req.method == "POST" and p.endswith("/sandboxes"):
                return httpx.Response(201, json={"id": "sbx_mismatch", "status": "running", "provider": "ec2", "slug": "ec2/2x4"})
            if req.method == "PUT" and p.endswith("/files/content"):
                workspace2[req.url.params["path"]] = req.content
                return httpx.Response(200, json={"path": req.url.params["path"]})
            if req.method == "GET" and p.endswith("/files"):
                return httpx.Response(200, json={"path": "/workspace", "entries": []})
            if req.method == "POST" and p.endswith("/exec"):
                env, out_bytes = evaluate_manifest_bytes(workspace2["/workspace/manifest.json"])
                bad_result = dict(env["result"], flagged_items=999)
                bad_bytes = canonical_json_bytes(bad_result)
                bad_env = dict(env, output_sha256=hashlib.sha256(bad_bytes).hexdigest(), result=bad_result)
                workspace2["/workspace/output.json"] = bad_bytes
                return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps(bad_env), "stderr": "", "duration_ms": 50})
            if req.method == "GET" and p.endswith("/files/content"):
                return httpx.Response(200, content=workspace2[req.url.params["path"]])
            if req.method == "DELETE" and p.endswith("/files/content"):
                return httpx.Response(200, json={})
            if req.method == "DELETE":
                return httpx.Response(200, json={"id": "sbx_mismatch", "status": "destroyed", "provider": "ec2", "slug": "ec2/2x4"})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            with EarthTraceFoundation(
                ":memory:",
                reviewer_authenticator=lambda r: True,
                sandcovery_runner_factory=self._runner_factory(mismatch_handler, tmpdir),
            ) as foundation:
                inv = _new_investigation(foundation)
                req = _approve_request(
                    foundation,
                    SandcoveryRemoteExecutionRequest(
                        investigation_id=inv.investigation_id,
                        manifest=_sample_manifest(inv.investigation_id),
                    ),
                )
                with self.assertRaises(ApprovalServiceError) as mm:
                    foundation.sandcovery.execute_and_compare(req)
                self.assertEqual(mm.exception.error.code, "APPROVAL.DISPATCH_FAILED")
                self.assertIsInstance(mm.exception.__cause__, RemoteWorkloadExecutionError)
                self.assertEqual(mm.exception.__cause__.error.code, "SANDCOVERY.COMPARISON_MISMATCH")
                conflicts = [
                    r for r in foundation.ledger.list_for_investigation(inv.investigation_id)
                    if r.evidence_type == EvidenceType.CONFLICT
                ]
                self.assertEqual(len(conflicts), 1)

    def test_timeout_uncertain_outcome_insufficient_credits_expired_and_rate_limits(self) -> None:
        # Insufficient credit (402) fails immediately without retries; timeout leaves UNKNOWN idempotency record.
        calls = {"create": 0}

        def credit_handler(req: httpx.Request) -> httpx.Response:
            if req.method == "POST" and req.url.path.endswith("/estimates"):
                return httpx.Response(200, json=_valid_free_estimate())
            if req.method == "POST" and req.url.path.endswith("/sandboxes"):
                calls["create"] += 1
                return httpx.Response(
                    402,
                    json={
                        "error": "insufficient_credit",
                        "balance_micro_usd": 0,
                        "hold_micro_usd": 1000,
                        "message": "Not enough credits",
                    },
                )
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            with EarthTraceFoundation(
                ":memory:",
                sandcovery_runner_factory=self._runner_factory(credit_handler, tmpdir),
            ) as foundation:
                inv = _new_investigation(foundation)
                req = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv.investigation_id,
                    manifest=_sample_manifest(inv.investigation_id),
                )
                with self.assertRaises(RemoteWorkloadExecutionError):
                    foundation.sandcovery.execute_and_compare(req, require_human_approval=False)
                self.assertEqual(calls["create"], 1)  # 402 is non-retryable!

        # Timeout marks operation_executions UNKNOWN and blocks retry.
        def timeout_handler(req: httpx.Request) -> httpx.Response:
            if req.method == "POST" and req.url.path.endswith("/estimates"):
                return httpx.Response(200, json=_valid_free_estimate())
            if req.method == "POST" and req.url.path.endswith("/sandboxes"):
                return httpx.Response(201, json={"id": "sbx_tmo", "status": "running", "provider": "ec2", "slug": "ec2/2x4"})
            if req.method in {"PUT", "GET"} and "/files" in req.url.path:
                return httpx.Response(200, json={"path": "/workspace", "entries": []})
            if req.method == "POST" and req.url.path.endswith("/exec"):
                raise TimeoutError("simulated timeout")
            if req.method == "DELETE":
                return httpx.Response(200, json={"id": "sbx_tmo", "status": "destroyed"})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            with EarthTraceFoundation(
                ":memory:",
                sandcovery_runner_factory=self._runner_factory(timeout_handler, tmpdir),
            ) as foundation:
                inv = _new_investigation(foundation)
                req = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv.investigation_id,
                    manifest=_sample_manifest(inv.investigation_id),
                    idempotency_key="idem-tmo-1",
                )
                with self.assertRaises(ReliabilityError) as tmo_err:
                    foundation.sandcovery.execute_and_compare(req, require_human_approval=False)
                self.assertEqual(tmo_err.exception.error.code, "SANDCOVERY.TIMEOUT")

                # Re-running same idempotency key is blocked by UNKNOWN outcome.
                with self.assertRaises(ReliabilityError) as blocked:
                    foundation.sandcovery.execute_and_compare(req, require_human_approval=False)
                self.assertEqual(blocked.exception.error.code, "RELIABILITY.UNCERTAIN_OUTCOME_BLOCKED")

        # Numerically equivalent outcome when formatting differs without violating semantics.
        local_env, local_bytes = evaluate_manifest_bytes(
            canonical_json_bytes(_sample_manifest(uuid4()).model_dump(mode="json"))
        )
        alt_remote_bytes = json.dumps(local_env["result"], indent=2).encode("utf-8")
        equiv = compare_local_and_remote_results(
            canonical_input_sha256=local_env["input_sha256"],
            local_envelope=local_env,
            local_output_bytes=local_bytes,
            remote_envelope=local_env,
            remote_output_bytes=alt_remote_bytes,
            remote_exit_code=0,
        )
        self.assertEqual(equiv.outcome, ComparisonOutcome.NUMERICALLY_EQUIVALENT)
        self.assertFalse(equiv.output_hash_equal)

    def test_fastapi_execute_endpoint_and_end_to_end_offline_demo(self) -> None:
        # 1) Full 12-step offline demonstration (zero credits).
        summary = run_phase5_demonstration(live_wellknown=False, live_sandcovery=False)
        self.assertEqual(summary["sandcovery"]["comparison"]["outcome"], "EXACT_MATCH")
        self.assertEqual(summary["sandcovery"]["cleanup_status"], "succeeded")
        self.assertGreaterEqual(len(summary["wellknown"]["recommendations"]), 3)
        self.assertGreaterEqual(summary["ledger_evidence_count"], 5)

        # 2) FastAPI route rejects missing approval and blocks secret manifests.
        workspace: dict[str, bytes] = {}

        def ok_handler(req: httpx.Request) -> httpx.Response:
            p = req.url.path
            if req.method == "POST" and p.endswith("/estimates"):
                return httpx.Response(200, json=_valid_free_estimate())
            if req.method == "POST" and p.endswith("/sandboxes"):
                return httpx.Response(201, json={"id": "sbx_api", "status": "running", "provider": "ec2", "slug": "ec2/2x4"})
            if req.method == "PUT" and p.endswith("/files/content"):
                workspace[req.url.params["path"]] = req.content
                return httpx.Response(200, json={"path": req.url.params["path"]})
            if req.method == "GET" and p.endswith("/files"):
                return httpx.Response(200, json={"path": "/workspace", "entries": []})
            if req.method == "POST" and p.endswith("/exec"):
                env, out_bytes = evaluate_manifest_bytes(workspace["/workspace/manifest.json"])
                workspace["/workspace/output.json"] = out_bytes
                return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps(env), "stderr": "", "duration_ms": 50})
            if req.method == "GET" and p.endswith("/files/content"):
                return httpx.Response(200, content=workspace[req.url.params["path"]])
            if req.method == "DELETE" and p.endswith("/files/content"):
                return httpx.Response(200, json={})
            if req.method == "DELETE":
                return httpx.Response(200, json={"id": "sbx_api", "status": "destroyed"})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            with EarthTraceFoundation(
                ":memory:",
                reviewer_authenticator=lambda r: r == "verified-reviewer",
                sandcovery_runner_factory=self._runner_factory(ok_handler, tmpdir),
            ) as foundation:
                inv = _new_investigation(foundation)
                manifest = _sample_manifest(inv.investigation_id)
                client = TestClient(create_app(foundation))

                # Unapproved HTTP call returns 403.
                no_app = client.post(
                    f"/investigations/{inv.investigation_id}/sandcovery/execute",
                    json={"manifest": manifest.model_dump(mode="json")},
                )
                self.assertEqual(no_app.status_code, 403)

                # Approve via authenticated foundation and succeed over HTTP.
                req = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv.investigation_id,
                    manifest=manifest,
                    ttl_seconds=180,
                )
                approved = _approve_request(foundation, req)
                ok_resp = client.post(
                    f"/investigations/{inv.investigation_id}/sandcovery/execute",
                    json={
                        "manifest": manifest.model_dump(mode="json"),
                        "approval_id": str(approved.approval_id),
                        "action_id": str(approved.action_id),
                        "ttl_seconds": 180,
                    },
                )
                self.assertEqual(ok_resp.status_code, 200)
                self.assertEqual(ok_resp.json()["comparison"]["outcome"], "EXACT_MATCH")

                # Manifest containing credential/token pattern is rejected cleanly by SecurityPolicySupervisor.
                secret_manifest = manifest.model_copy(
                    update={"description": "Bearer ghp_0123456789abcdef0123456789abcdef0123 secret leak"}
                )
                sec_resp = client.post(
                    f"/investigations/{inv.investigation_id}/sandcovery/execute",
                    json={"manifest": secret_manifest.model_dump(mode="json")},
                )
                self.assertEqual(sec_resp.status_code, 400)

    def test_expired_sandbox_truncated_stdout_and_rate_limiting_fail_closed(self) -> None:
        calls = {"create": 0}

        def expired_and_truncated_handler(req: httpx.Request) -> httpx.Response:
            p = req.url.path
            if req.method == "POST" and p.endswith("/estimates"):
                return httpx.Response(200, json=_valid_free_estimate())
            if req.method == "POST" and p.endswith("/sandboxes"):
                calls["create"] += 1
                if calls["create"] == 1:
                    return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "rate_limited", "message": "Wait"})
                return httpx.Response(201, json={"id": "sbx_exp", "status": "running", "provider": "ec2", "slug": "ec2/2x4"})
            if req.method == "PUT" and p.endswith("/files/content"):
                return httpx.Response(200, json={"path": req.url.params["path"]})
            if req.method == "GET" and p.endswith("/files"):
                return httpx.Response(200, json={"path": "/workspace", "entries": []})
            if req.method == "POST" and p.endswith("/exec"):
                if calls["create"] == 2:
                    return httpx.Response(200, json={"exit_code": 0, "stdout": "{truncated", "stderr": "", "duration_ms": 10})
                return httpx.Response(409, json={"error": "conflict", "message": "The sandbox is not running."})
            if req.method == "DELETE":
                return httpx.Response(200, json={"id": "sbx_exp", "status": "destroyed"})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            with EarthTraceFoundation(
                ":memory:",
                sandcovery_runner_factory=self._runner_factory(expired_and_truncated_handler, tmpdir),
            ) as foundation:
                inv = _new_investigation(foundation)
                req = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv.investigation_id,
                    manifest=_sample_manifest(inv.investigation_id),
                )
                # First run retries 429 once, creates sandbox, hits truncated stdout.
                with self.assertRaises(RemoteWorkloadExecutionError) as trunc_err:
                    foundation.sandcovery.execute_and_compare(req, require_human_approval=False)
                self.assertEqual(trunc_err.exception.error.code, "SANDCOVERY.INVALID_REMOTE_STDOUT")

                # Next run hits 409 expired/not-running sandbox cleanly.
                with self.assertRaises(RemoteWorkloadExecutionError) as exp_err:
                    foundation.sandcovery.execute_and_compare(req, require_human_approval=False)
                self.assertEqual(exp_err.exception.error.code, "SANDCOVERY.REMOTE_EXECUTION_FAILED")


class SandcoveryCostGuardHardeningTests(unittest.TestCase):
    def test_free_only_and_paid_disabled_reject_non_free_malformed_and_invalid_estimates(self) -> None:
        create_calls = 0
        current_estimate: dict[str, object] = _valid_free_estimate()

        def guard_handler(req: httpx.Request) -> httpx.Response:
            nonlocal create_calls
            if req.method == "POST" and req.url.path.endswith("/estimates"):
                return httpx.Response(200, json=current_estimate)
            if req.method == "POST" and req.url.path.endswith("/sandboxes"):
                create_calls += 1
                return httpx.Response(500, json={"error": "should_never_be_reached"})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            factory = lambda **kw: SandcoveryExecutionService(
                api_key="ak_guard_test",
                transport=httpx.MockTransport(guard_handler),
                execution_log_path=Path(tmpdir) / "guard.jsonl",
                poll_interval_seconds=0,
                **kw,
            )
            with EarthTraceFoundation(
                ":memory:",
                reviewer_authenticator=lambda r: r == "verified-reviewer",
                sandcovery_runner_factory=factory,
            ) as foundation:
                inv = _new_investigation(foundation)
                base_manifest = _sample_manifest(inv.investigation_id)

                # Excessive TTL rejected at request contract and service boundary.
                with self.assertRaises(ValidationError):
                    SandcoveryRemoteExecutionRequest(
                        investigation_id=inv.investigation_id,
                        manifest=base_manifest,
                        ttl_seconds=360,
                    )
                with self.assertRaises(ValidationError):
                    SandcoveryRemoteExecutionRequest(
                        investigation_id=inv.investigation_id,
                        manifest=base_manifest,
                        ttl_seconds=240,
                        max_permitted_ttl_seconds=180,
                    )

                svc_capped = SandcoveryRemoteWorkloadService(
                    ledger=foundation.ledger,
                    audit=foundation.audit,
                    approvals=foundation.approvals,
                    security=foundation.security,
                    reliability=foundation.reliability,
                    runner_factory=factory,
                    max_permitted_ttl_seconds=120,
                )
                req_over_svc_ttl = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv.investigation_id,
                    manifest=base_manifest,
                    ttl_seconds=180,
                )
                with self.assertRaises(RemoteWorkloadExecutionError) as ttl_err:
                    svc_capped.execute_and_compare(req_over_svc_ttl, require_human_approval=False)
                self.assertEqual(ttl_err.exception.error.code, "SANDCOVERY.TTL_EXCEEDED")
                self.assertEqual(create_calls, 0)

                base_req = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv.investigation_id,
                    manifest=base_manifest,
                    ttl_seconds=180,
                    spending_policy=SandcoverySpendingPolicy.FREE_ONLY,
                )

                rejection_cases: list[tuple[str, dict[str, object], SandcoverySpendingPolicy, str]] = [
                    (
                        "credit_paid_under_free_only",
                        {"data": [{"provider": "ec2", "slug": "ec2/2x4", "capacity": ["sandcovery"], "hourly_micro_usd": 129200, "ttl_micro_usd": 4307, "rate_card_version": "2026-12-03"}]},
                        SandcoverySpendingPolicy.FREE_ONLY,
                        "COST.FREE_CAPACITY_REQUIRED",
                    ),
                    (
                        "credit_paid_under_paid_disabled",
                        {"data": [{"provider": "ec2", "slug": "ec2/2x4", "capacity": ["sandcovery"], "hourly_micro_usd": 129200, "ttl_micro_usd": 4307, "rate_card_version": "2026-12-03"}]},
                        SandcoverySpendingPolicy.PAID_DISABLED,
                        "COST.PAID_CAPACITY_DISABLED",
                    ),
                    (
                        "own_capacity_rejected_under_paid_disabled",
                        {"data": [{"provider": "ec2", "slug": "ec2/2x4", "capacity": ["own"], "hourly_micro_usd": 129200, "ttl_micro_usd": 4307, "rate_card_version": "2026-12-03"}]},
                        SandcoverySpendingPolicy.PAID_DISABLED,
                        "COST.PAID_CAPACITY_DISABLED",
                    ),
                    (
                        "own_capacity_rejected_under_free_only",
                        {"data": [{"provider": "ec2", "slug": "ec2/2x4", "capacity": ["own"], "hourly_micro_usd": 129200, "ttl_micro_usd": 4307, "rate_card_version": "2026-12-03"}]},
                        SandcoverySpendingPolicy.FREE_ONLY,
                        "COST.FREE_CAPACITY_REQUIRED",
                    ),
                    (
                        "hybrid_spill_free_and_sandcovery_rejected_under_free_only",
                        {"data": [{"provider": "ec2", "slug": "ec2/2x4", "capacity": ["free", "sandcovery"], "hourly_micro_usd": 129200, "ttl_micro_usd": 4307, "rate_card_version": "2026-12-03"}]},
                        SandcoverySpendingPolicy.FREE_ONLY,
                        "COST.FREE_CAPACITY_REQUIRED",
                    ),
                    (
                        "missing_capacity_list_rejected",
                        {"data": [{"provider": "ec2", "slug": "ec2/2x4", "hourly_micro_usd": 129200, "ttl_micro_usd": 4307, "rate_card_version": "2026-12-03"}]},
                        SandcoverySpendingPolicy.FREE_ONLY,
                        "SANDCOVERY.INVALID_ESTIMATE",
                    ),
                    (
                        "empty_capacity_list_rejected",
                        {"data": [{"provider": "ec2", "slug": "ec2/2x4", "capacity": [], "hourly_micro_usd": 129200, "ttl_micro_usd": 4307, "rate_card_version": "2026-12-03"}]},
                        SandcoverySpendingPolicy.FREE_ONLY,
                        "SANDCOVERY.INVALID_ESTIMATE",
                    ),
                    (
                        "unknown_capacity_value_rejected",
                        {"data": [{"provider": "ec2", "slug": "ec2/2x4", "capacity": ["unlisted"], "hourly_micro_usd": 129200, "ttl_micro_usd": 4307, "rate_card_version": "2026-12-03"}]},
                        SandcoverySpendingPolicy.FREE_ONLY,
                        "SANDCOVERY.INVALID_ESTIMATE",
                    ),
                    (
                        "empty_data_list_rejected",
                        {"data": []},
                        SandcoverySpendingPolicy.FREE_ONLY,
                        "SANDCOVERY.INVALID_ESTIMATE",
                    ),
                    (
                        "missing_data_key_rejected",
                        {"estimates": []},
                        SandcoverySpendingPolicy.FREE_ONLY,
                        "SANDCOVERY.INVALID_ESTIMATE",
                    ),
                    (
                        "missing_ttl_price_rejected",
                        {"data": [{"provider": "ec2", "slug": "ec2/2x4", "capacity": ["free"], "hourly_micro_usd": 0, "rate_card_version": "2026-12-03"}]},
                        SandcoverySpendingPolicy.FREE_ONLY,
                        "SANDCOVERY.INVALID_ESTIMATE",
                    ),
                    (
                        "runtime_slug_mismatch_rejected",
                        {"data": [{"provider": "fly", "slug": "fly/8x32", "capacity": ["free"], "hourly_micro_usd": 0, "ttl_micro_usd": 0, "rate_card_version": "2026-12-03"}]},
                        SandcoverySpendingPolicy.FREE_ONLY,
                        "SANDCOVERY.ESTIMATE_RUNTIME_MISMATCH",
                    ),
                ]

                for label, payload, policy, expected_code in rejection_cases:
                    current_estimate = payload
                    req_case = base_req.model_copy(update={"spending_policy": policy})
                    with self.assertRaises(RemoteWorkloadExecutionError, msg=label) as err:
                        foundation.sandcovery.execute_and_compare(req_case, require_human_approval=False)
                    self.assertEqual(err.exception.error.code, expected_code, label)
                    self.assertEqual(create_calls, 0, f"create_sandbox must not be called for {label}")

                audits = foundation.audit.list_for_investigation(inv.investigation_id)
                denied_audits = [a for a in audits if a.event_type == AuditEventType.SECURITY_DECISION]
                self.assertEqual(len(denied_audits), len(rejection_cases))

    def test_paid_explicitly_authorized_approval_binding_ttl_and_estimate_drift(self) -> None:
        create_calls = 0
        workspace: dict[str, bytes] = {}
        paid_estimate_ttl = 2154

        def paid_handler(req: httpx.Request) -> httpx.Response:
            nonlocal create_calls
            p = req.url.path
            if req.method == "POST" and p.endswith("/estimates"):
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "provider": "ec2",
                                "slug": "ec2/1x2",
                                "capacity": ["sandcovery"],
                                "hourly_micro_usd": 64600,
                                "ttl_micro_usd": paid_estimate_ttl,
                                "rate_card_version": "2026-12-03",
                            }
                        ]
                    },
                )
            if req.method == "POST" and p.endswith("/sandboxes"):
                create_calls += 1
                return httpx.Response(201, json={"id": "sbx_paid_ok", "status": "running", "provider": "ec2", "slug": "ec2/1x2"})
            if req.method == "PUT" and p.endswith("/files/content"):
                workspace[req.url.params["path"]] = req.content
                return httpx.Response(200, json={"path": req.url.params["path"]})
            if req.method == "GET" and p.endswith("/files"):
                return httpx.Response(200, json={"path": "/workspace", "entries": []})
            if req.method == "POST" and p.endswith("/exec"):
                env, out_bytes = evaluate_manifest_bytes(workspace["/workspace/manifest.json"])
                workspace["/workspace/output.json"] = out_bytes
                return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps(env), "stderr": "", "duration_ms": 40})
            if req.method == "GET" and p.endswith("/files/content"):
                return httpx.Response(200, content=workspace[req.url.params["path"]])
            if req.method == "DELETE" and p.endswith("/files/content"):
                return httpx.Response(200, json={})
            if req.method == "DELETE":
                return httpx.Response(200, json={"id": "sbx_paid_ok", "status": "destroyed"})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            factory = self._runner_factory(paid_handler, tmpdir)

            # 1) Default foundation refuses PAID_EXPLICITLY_AUTHORIZED (disabled by default).
            with EarthTraceFoundation(
                ":memory:",
                reviewer_authenticator=lambda r: r == "verified-reviewer",
                sandcovery_runner_factory=factory,
            ) as default_foundation:
                inv0 = _new_investigation(default_foundation)
                req0 = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv0.investigation_id,
                    manifest=_sample_manifest(inv0.investigation_id),
                    slug="ec2/1x2",
                    ttl_seconds=60,
                    spending_policy=SandcoverySpendingPolicy.PAID_EXPLICITLY_AUTHORIZED,
                    max_estimated_micro_usd=2500,
                )
                req0_approved = _approve_request(default_foundation, req0)
                with self.assertRaises(RemoteWorkloadExecutionError) as disabled_err:
                    default_foundation.sandcovery.execute_and_compare(req0_approved, require_human_approval=True)
                self.assertEqual(disabled_err.exception.error.code, "COST.PAID_POLICY_DISABLED")
                self.assertEqual(create_calls, 0)

            # 2) Paid-enabled service still rejects unapproved, mismatched-investigation, changed runtime/TTL, and estimate drift.
            with EarthTraceFoundation(
                ":memory:",
                reviewer_authenticator=lambda r: r == "verified-reviewer",
                sandcovery_runner_factory=factory,
                allow_paid_sandcovery=True,
            ) as foundation:
                inv1 = _new_investigation(foundation)
                inv2 = _new_investigation(foundation)
                req1 = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv1.investigation_id,
                    manifest=_sample_manifest(inv1.investigation_id),
                    slug="ec2/1x2",
                    ttl_seconds=60,
                    spending_policy=SandcoverySpendingPolicy.PAID_EXPLICITLY_AUTHORIZED,
                    max_estimated_micro_usd=2500,
                )

                # Cannot bypass approval for paid execution even with require_human_approval=False.
                with self.assertRaises(RemoteWorkloadExecutionError) as no_auth_err:
                    foundation.sandcovery.execute_and_compare(req1, require_human_approval=False)
                self.assertEqual(no_auth_err.exception.error.code, "COST.PAID_AUTHORIZATION_REQUIRED")
                self.assertEqual(create_calls, 0)

                approved_req1 = _approve_request(foundation, req1)

                # Approval for inv1 rejected when used on inv2.
                wrong_inv_manifest = approved_req1.manifest.model_copy(update={"investigation_id": inv2.investigation_id})
                wrong_inv_req = approved_req1.model_copy(
                    update={"investigation_id": inv2.investigation_id, "manifest": wrong_inv_manifest}
                )
                with self.assertRaises(ApprovalServiceError) as cross_inv_err:
                    foundation.sandcovery.execute_and_compare(wrong_inv_req, require_human_approval=True)
                self.assertIn("INVESTIGATION", cross_inv_err.exception.error.code)
                self.assertEqual(create_calls, 0)

                # Changing runtime slug invalidates approval hash.
                changed_slug = approved_req1.model_copy(update={"slug": "ec2/2x4"})
                with self.assertRaises(ApprovalServiceError) as slug_err:
                    foundation.sandcovery.execute_and_compare(changed_slug, require_human_approval=True)
                self.assertEqual(slug_err.exception.error.code, "APPROVAL.PARAMETERS_CHANGED")
                self.assertEqual(create_calls, 0)

                # Changing TTL invalidates approval hash.
                changed_ttl = approved_req1.model_copy(update={"ttl_seconds": 120})
                with self.assertRaises(ApprovalServiceError) as ttl_hash_err:
                    foundation.sandcovery.execute_and_compare(changed_ttl, require_human_approval=True)
                self.assertEqual(ttl_hash_err.exception.error.code, "APPROVAL.PARAMETERS_CHANGED")
                self.assertEqual(create_calls, 0)

                # Post-approval estimate drift above ceiling rejects at preflight BEFORE consuming approval.
                paid_estimate_ttl = 4000
                with self.assertRaises(RemoteWorkloadExecutionError) as pre_drift_err:
                    foundation.sandcovery.execute_and_compare(approved_req1, require_human_approval=True)
                self.assertEqual(pre_drift_err.exception.error.code, "COST.ESTIMATE_EXCEEDS_AUTHORIZED_CEILING")
                self.assertEqual(create_calls, 0)
                with foundation.database.transaction(write=False) as conn:
                    rows = conn.execute(
                        "SELECT status FROM action_executions WHERE action_id = ?",
                        (str(approved_req1.action_id),),
                    ).fetchall()
                self.assertEqual(rows, [])

                # Once estimate returns within ceiling, the unconsumed approval still executes cleanly.
                paid_estimate_ttl = 2154
                report = foundation.sandcovery.execute_and_compare(approved_req1, require_human_approval=True)
                self.assertEqual(create_calls, 1)
                self.assertEqual(report.comparison.outcome, ComparisonOutcome.EXACT_MATCH)
                self.assertEqual(report.cost_estimate_ttl_micro_usd, 2154)
                assert report.preflight is not None
                self.assertEqual(report.preflight.spending_policy, SandcoverySpendingPolicy.PAID_EXPLICITLY_AUTHORIZED)
                self.assertEqual(report.preflight.primary_capacity, SandcoveryCapacityType.SANDCOVERY)
                with foundation.database.transaction(write=False) as conn:
                    completed_row = conn.execute(
                        "SELECT status FROM action_executions WHERE action_id = ?",
                        (str(approved_req1.action_id),),
                    ).fetchone()
                self.assertIsNotNone(completed_row)
                self.assertEqual(completed_row["status"], "COMPLETED")

                # Re-running the same approval is still blocked by single-use replay protection.
                with self.assertRaises(ApprovalServiceError) as replay_err:
                    foundation.sandcovery.execute_and_compare(approved_req1, require_human_approval=True)
                self.assertEqual(replay_err.exception.error.code, "APPROVAL.REPLAY_BLOCKED")

                # TOCTOU drift between pre-dispatch preflight (2154) and immediate pre-sandbox revalidation (4000)
                # aborts before create_sandbox and records UNKNOWN.
                estimate_calls = {"n": 0}

                def toctou_handler(req: httpx.Request) -> httpx.Response:
                    if req.method == "POST" and req.url.path.endswith("/estimates"):
                        estimate_calls["n"] += 1
                        price = 2154 if estimate_calls["n"] == 1 else 4000
                        return httpx.Response(
                            200,
                            json={
                                "data": [
                                    {
                                        "provider": "ec2",
                                        "slug": "ec2/1x2",
                                        "capacity": ["sandcovery"],
                                        "hourly_micro_usd": 64600,
                                        "ttl_micro_usd": price,
                                        "rate_card_version": "2026-12-03",
                                    }
                                ]
                            },
                        )
                    return paid_handler(req)

                toctou_svc = SandcoveryRemoteWorkloadService(
                    ledger=foundation.ledger,
                    audit=foundation.audit,
                    approvals=foundation.approvals,
                    security=foundation.security,
                    reliability=foundation.reliability,
                    runner_factory=self._runner_factory(toctou_handler, tmpdir),
                    allow_paid_policies=True,
                )
                req_toctou = _approve_request(
                    foundation,
                    SandcoveryRemoteExecutionRequest(
                        investigation_id=inv1.investigation_id,
                        manifest=_sample_manifest(inv1.investigation_id),
                        slug="ec2/1x2",
                        ttl_seconds=60,
                        spending_policy=SandcoverySpendingPolicy.PAID_EXPLICITLY_AUTHORIZED,
                        max_estimated_micro_usd=2500,
                    ),
                )
                with self.assertRaises(ApprovalServiceError) as toctou_err:
                    toctou_svc.execute_and_compare(req_toctou, require_human_approval=True)
                self.assertEqual(toctou_err.exception.error.code, "APPROVAL.DISPATCH_FAILED")
                self.assertIsInstance(toctou_err.exception.__cause__, RemoteWorkloadExecutionError)
                self.assertEqual(toctou_err.exception.__cause__.error.code, "COST.ESTIMATE_EXCEEDS_AUTHORIZED_CEILING")
                self.assertEqual(create_calls, 1)
                with foundation.database.transaction(write=False) as conn:
                    unknown_row = conn.execute(
                        "SELECT status FROM action_executions WHERE action_id = ?",
                        (str(req_toctou.action_id),),
                    ).fetchone()
                self.assertIsNotNone(unknown_row)
                self.assertEqual(unknown_row["status"], "UNKNOWN")

    def test_wildcard_slug_pinning_paid_selection_and_full_parameter_binding(self) -> None:
        create_bodies: list[dict[str, object]] = []
        workspace: dict[str, bytes] = {}
        current_estimates: dict[str, object] = {
            "data": [
                {
                    "provider": "fly",
                    "slug": "fly/2x4",
                    "capacity": ["own"],
                    "hourly_micro_usd": 90000,
                    "ttl_micro_usd": 3000,
                    "rate_card_version": "2026-12-03",
                },
                {
                    "provider": "ec2",
                    "slug": "ec2/2x4",
                    "capacity": ["free"],
                    "hourly_micro_usd": 11727,
                    "ttl_micro_usd": 587,
                    "rate_card_version": "2026-12-03",
                },
            ]
        }

        def routing_handler(req: httpx.Request) -> httpx.Response:
            p = req.url.path
            if req.method == "POST" and p.endswith("/estimates"):
                return httpx.Response(200, json=current_estimates)
            if req.method == "POST" and p.endswith("/sandboxes"):
                body = json.loads(req.content.decode("utf-8"))
                create_bodies.append(body)
                resolved_slug = str(body["slug"])
                resolved_provider = resolved_slug.split("/", 1)[0]
                return httpx.Response(
                    201,
                    json={"id": "sbx_pinned", "status": "running", "provider": resolved_provider, "slug": resolved_slug},
                )
            if req.method == "PUT" and p.endswith("/files/content"):
                workspace[req.url.params["path"]] = req.content
                return httpx.Response(200, json={"path": req.url.params["path"]})
            if req.method == "GET" and p.endswith("/files"):
                return httpx.Response(200, json={"path": "/workspace", "entries": []})
            if req.method == "POST" and p.endswith("/exec"):
                env, out_bytes = evaluate_manifest_bytes(workspace["/workspace/manifest.json"])
                workspace["/workspace/output.json"] = out_bytes
                return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps(env), "stderr": "", "duration_ms": 25})
            if req.method == "GET" and p.endswith("/files/content"):
                return httpx.Response(200, content=workspace[req.url.params["path"]])
            if req.method == "DELETE" and p.endswith("/files/content"):
                return httpx.Response(200, json={})
            if req.method == "DELETE":
                return httpx.Response(200, json={"id": "sbx_pinned", "status": "destroyed"})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            factory = self._runner_factory(routing_handler, tmpdir)
            with EarthTraceFoundation(
                ":memory:",
                reviewer_authenticator=lambda r: r == "verified-reviewer",
                sandcovery_runner_factory=factory,
                allow_paid_sandcovery=True,
            ) as foundation:
                inv = _new_investigation(foundation)
                base_manifest = _sample_manifest(inv.investigation_id)

                # 1) Router slug sandcovery/2x4 resolves to pure-free ec2/2x4 and pins it into POST /sandboxes.
                router_req = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv.investigation_id,
                    manifest=base_manifest,
                    slug="sandcovery/2x4",
                    ttl_seconds=180,
                )
                approved_router = _approve_request(foundation, router_req)
                report = foundation.sandcovery.execute_and_compare(approved_router, require_human_approval=True)
                self.assertEqual(report.slug, "ec2/2x4")
                self.assertEqual(create_bodies[-1]["slug"], "ec2/2x4")
                self.assertNotEqual(create_bodies[-1]["slug"], "sandcovery/2x4")

                # 2) PAID_EXPLICITLY_AUTHORIZED prefers pure free within ceiling over paid candidates.
                paid_free_req = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv.investigation_id,
                    manifest=_sample_manifest(inv.investigation_id),
                    slug="sandcovery/2x4",
                    ttl_seconds=180,
                    spending_policy=SandcoverySpendingPolicy.PAID_EXPLICITLY_AUTHORIZED,
                    max_estimated_micro_usd=5000,
                )
                preflight_free = foundation.sandcovery.preflight_estimate(paid_free_req)
                self.assertEqual(preflight_free.selected_slug, "ec2/2x4")
                self.assertEqual(preflight_free.primary_capacity, SandcoveryCapacityType.FREE)

                # 3) PAID_EXPLICITLY_AUTHORIZED picks lowest-cost compatible candidate when no free exists.
                current_estimates = {
                    "data": [
                        {
                            "provider": "fly",
                            "slug": "fly/2x4",
                            "capacity": ["sandcovery"],
                            "hourly_micro_usd": 180000,
                            "ttl_micro_usd": 4500,
                            "rate_card_version": "2026-12-03",
                        },
                        {
                            "provider": "ec2",
                            "slug": "ec2/2x4",
                            "capacity": ["sandcovery"],
                            "hourly_micro_usd": 120000,
                            "ttl_micro_usd": 2000,
                            "rate_card_version": "2026-12-03",
                        },
                    ]
                }
                cheapest_decision = foundation.sandcovery.preflight_estimate(paid_free_req)
                self.assertEqual(cheapest_decision.selected_slug, "ec2/2x4")
                self.assertEqual(cheapest_decision.ttl_micro_usd, 2000)

                # Pinning selected_slug in approval hash prevents post-approval switching to another runtime.
                pinned_req = paid_free_req.model_copy(update={"selected_slug": cheapest_decision.selected_slug})
                approved_pinned = _approve_request(foundation, pinned_req)
                swapped_selected = approved_pinned.model_copy(update={"selected_slug": "fly/2x4"})
                with self.assertRaises(ApprovalServiceError) as sel_err:
                    foundation.sandcovery.execute_and_compare(swapped_selected, require_human_approval=True)
                self.assertEqual(sel_err.exception.error.code, "APPROVAL.PARAMETERS_CHANGED")

                # Full parameter-binding tampering tests (manifest, policy, ceiling, max_ttl, max_transfer, data_designation).
                tampered_manifest = approved_pinned.manifest.model_copy(update={"threshold": 0.9})
                tampered_designation = approved_pinned.manifest.model_copy(update={"data_designation": DataDesignation.REAL})
                tamper_variants = [
                    approved_pinned.model_copy(update={"manifest": tampered_manifest}),
                    approved_pinned.model_copy(update={"spending_policy": SandcoverySpendingPolicy.FREE_ONLY}),
                    approved_pinned.model_copy(update={"max_estimated_micro_usd": 6000}),
                    approved_pinned.model_copy(update={"max_permitted_ttl_seconds": 240}),
                    approved_pinned.model_copy(update={"max_transfer_bytes": 512 * 1024}),
                    approved_pinned.model_copy(update={"manifest": tampered_designation}),
                ]
                count_before = len(create_bodies)
                for variant in tamper_variants:
                    with self.assertRaises(ApprovalServiceError) as tamper_err:
                        foundation.sandcovery.execute_and_compare(variant, require_human_approval=True)
                    self.assertEqual(tamper_err.exception.error.code, "APPROVAL.PARAMETERS_CHANGED")
                self.assertEqual(len(create_bodies), count_before)

                # Ambiguous tied lowest-cost unpinned wildcard estimates are rejected before sandbox creation.
                current_estimates = {
                    "data": [
                        {
                            "provider": "fly",
                            "slug": "fly/2x4",
                            "capacity": ["sandcovery"],
                            "hourly_micro_usd": 100000,
                            "ttl_micro_usd": 2000,
                            "rate_card_version": "2026-12-03",
                        },
                        {
                            "provider": "modal",
                            "slug": "modal/2x4",
                            "capacity": ["sandcovery"],
                            "hourly_micro_usd": 100000,
                            "ttl_micro_usd": 2000,
                            "rate_card_version": "2026-12-03",
                        },
                    ]
                }
                ambig_req = _approve_request(
                    foundation,
                    paid_free_req.model_copy(update={"selected_slug": None}),
                )
                with self.assertRaises(RemoteWorkloadExecutionError) as ambig_err:
                    foundation.sandcovery.execute_and_compare(ambig_req, require_human_approval=True)
                self.assertEqual(ambig_err.exception.error.code, "SANDCOVERY.AMBIGUOUS_ESTIMATE")
                self.assertEqual(len(create_bodies), count_before)
                with foundation.database.transaction(write=False) as conn:
                    ambig_rows = conn.execute(
                        "SELECT status FROM action_executions WHERE action_id = ?",
                        (str(ambig_req.action_id),),
                    ).fetchall()
                self.assertEqual(ambig_rows, [])

    def test_transfer_size_input_hash_mismatch_cleanup_failure_and_http_status_guards(self) -> None:
        workspace: dict[str, bytes] = {}
        mode = {"case": "size_mismatch"}
        estimate_calls = 0

        def edge_handler(req: httpx.Request) -> httpx.Response:
            nonlocal estimate_calls
            p = req.url.path
            if req.method == "POST" and p.endswith("/estimates"):
                estimate_calls += 1
                if mode["case"] == "paid_estimate":
                    return httpx.Response(
                        200,
                        json={
                            "data": [
                                {
                                    "provider": "ec2",
                                    "slug": "ec2/2x4",
                                    "capacity": ["sandcovery"],
                                    "hourly_micro_usd": 129200,
                                    "ttl_micro_usd": 4307,
                                    "rate_card_version": "2026-12-03",
                                }
                            ]
                        },
                    )
                return httpx.Response(200, json=_valid_free_estimate())
            if req.method == "POST" and p.endswith("/sandboxes"):
                return httpx.Response(201, json={"id": "sbx_edge", "status": "running", "provider": "ec2", "slug": "ec2/2x4"})
            if req.method == "PUT" and p.endswith("/files/content"):
                workspace[req.url.params["path"]] = req.content
                return httpx.Response(200, json={"path": req.url.params["path"]})
            if req.method == "GET" and p.endswith("/files"):
                reported_size = 999 if mode["case"] == "size_mismatch" else len(workspace.get("/workspace/manifest.json", b""))
                return httpx.Response(
                    200,
                    json={
                        "path": "/workspace",
                        "entries": [
                            {
                                "name": "manifest.json",
                                "path": "/workspace/manifest.json",
                                "type": "file",
                                "size_bytes": reported_size,
                                "modified_at": "2026-12-12T10:00:00Z",
                            }
                        ],
                    },
                )
            if req.method == "POST" and p.endswith("/exec"):
                env, out_bytes = evaluate_manifest_bytes(workspace["/workspace/manifest.json"])
                if mode["case"] == "input_hash_mismatch":
                    env = dict(env, input_sha256="0" * 64)
                workspace["/workspace/output.json"] = out_bytes
                return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps(env), "stderr": "", "duration_ms": 20})
            if req.method == "GET" and p.endswith("/files/content"):
                return httpx.Response(200, content=workspace[req.url.params["path"]])
            if req.method == "DELETE" and p.endswith("/files/content"):
                return httpx.Response(200, json={})
            if req.method == "DELETE":
                if mode["case"] == "cleanup_fail_after_ok":
                    return httpx.Response(500, json={"error": "cleanup_error", "message": "Destroy failed"})
                return httpx.Response(200, json={"id": "sbx_edge", "status": "destroyed"})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            with EarthTraceFoundation(
                ":memory:",
                reviewer_authenticator=lambda r: r == "verified-reviewer",
                sandcovery_runner_factory=self._runner_factory(edge_handler, tmpdir),
            ) as foundation:
                inv = _new_investigation(foundation)
                req = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv.investigation_id,
                    manifest=_sample_manifest(inv.investigation_id),
                )

                # 1) Uploaded transfer-size mismatch rejected.
                mode["case"] = "size_mismatch"
                with self.assertRaises(RemoteWorkloadExecutionError) as sz_err:
                    foundation.sandcovery.execute_and_compare(req, require_human_approval=False)
                self.assertEqual(sz_err.exception.error.code, "SANDCOVERY.TRANSFER_SIZE_MISMATCH")

                # 2) Input SHA-256 mismatch reported in remote stdout rejected.
                mode["case"] = "input_hash_mismatch"
                with self.assertRaises(RemoteWorkloadExecutionError) as ih_err:
                    foundation.sandcovery.execute_and_compare(req, require_human_approval=False)
                self.assertEqual(ih_err.exception.error.code, "SANDCOVERY.INPUT_HASH_MISMATCH")

                # 3) Successful remote execution followed by sandbox destroy failure preserves cleanup_status='failed'.
                mode["case"] = "cleanup_fail_after_ok"
                report = foundation.sandcovery.execute_and_compare(req, require_human_approval=False)
                self.assertEqual(report.comparison.outcome, ComparisonOutcome.EXACT_MATCH)
                self.assertEqual(report.cleanup_status, "failed")
                tool_records = [
                    r for r in foundation.ledger.list_for_investigation(inv.investigation_id)
                    if r.evidence_type == EvidenceType.TOOL and r.structured_result.get("sandbox_id") == "sbx_edge"
                ]
                self.assertEqual(tool_records[0].structured_result["cleanup_status"], "failed")

                # 4) FastAPI returns 403 for COST.* policy denial and leaves approval unconsumed.
                app = create_app(foundation, data_directory=tmpdir)
                client = TestClient(app)
                paid_policy_resp = client.post(
                    f"/investigations/{inv.investigation_id}/sandcovery/execute",
                    json={
                        "manifest": _sample_manifest(inv.investigation_id).model_dump(mode="json"),
                        "spending_policy": "PAID_EXPLICITLY_AUTHORIZED",
                        "max_estimated_micro_usd": 5000,
                    },
                )
                self.assertEqual(paid_policy_resp.status_code, 403)
                self.assertEqual(paid_policy_resp.json()["detail"]["code"], "COST.PAID_POLICY_DISABLED")

                mode["case"] = "paid_estimate"
                approved_free_only = _approve_request(foundation, req)
                free_denied_resp = client.post(
                    f"/investigations/{inv.investigation_id}/sandcovery/execute",
                    json={
                        "manifest": approved_free_only.manifest.model_dump(mode="json"),
                        "approval_id": str(approved_free_only.approval_id),
                        "action_id": str(approved_free_only.action_id),
                    },
                )
                self.assertEqual(free_denied_resp.status_code, 403)
                self.assertEqual(free_denied_resp.json()["detail"]["code"], "COST.FREE_CAPACITY_REQUIRED")
                with foundation.database.transaction(write=False) as conn:
                    row = conn.execute(
                        "SELECT status FROM action_executions WHERE action_id = ?",
                        (str(approved_free_only.action_id),),
                    ).fetchone()
                self.assertIsNone(row)

                # 5) Terminal/cancelled states (CANCELLED, COMPLETED, FAILED) rejected by orchestrator & API (409).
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
                        data_directory=Path(tmpdir),
                        sandcovery_service=foundation.sandcovery,
                    )
                )
                mode["case"] = "ok"
                calls_before_terminal = estimate_calls

                # Cancel inv and verify orchestrator + HTTP 409 rejection.
                snap = foundation.state.get(inv.investigation_id)
                foundation.state.transition(
                    InvestigationTransitionRequest(
                        investigation_id=inv.investigation_id,
                        expected_state=snap.investigation.status,
                        expected_version=snap.version,
                        next_state=InvestigationStatus.CANCELLED,
                        actor="test-operator",
                        actor_type=AuditActorType.HUMAN,
                        reason="Cancelled for terminal check",
                    )
                )
                with self.assertRaises(RemoteWorkloadExecutionError) as orch_cancel_err:
                    orchestrator.execute_remote_manifest_workload(req, require_human_approval=False)
                self.assertEqual(orch_cancel_err.exception.error.code, "SANDCOVERY.TERMINAL_OR_CANCELLED")
                cancel_http = client.post(
                    f"/investigations/{inv.investigation_id}/sandcovery/execute",
                    json={"manifest": req.manifest.model_dump(mode="json")},
                )
                self.assertEqual(cancel_http.status_code, 409)

                # FAILED investigation rejected by orchestrator & API (409).
                inv_failed = _new_investigation(foundation)
                snap_f = foundation.state.get(inv_failed.investigation_id)
                foundation.state.transition(
                    InvestigationTransitionRequest(
                        investigation_id=inv_failed.investigation_id,
                        expected_state=snap_f.investigation.status,
                        expected_version=snap_f.version,
                        next_state=InvestigationStatus.FAILED,
                        actor="test-operator",
                        actor_type=AuditActorType.SYSTEM,
                        reason="Failed state check",
                    )
                )
                req_f = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv_failed.investigation_id,
                    manifest=_sample_manifest(inv_failed.investigation_id),
                )
                with self.assertRaises(RemoteWorkloadExecutionError) as orch_fail_err:
                    orchestrator.execute_remote_manifest_workload(req_f, require_human_approval=False)
                self.assertEqual(orch_fail_err.exception.error.code, "SANDCOVERY.TERMINAL_OR_CANCELLED")
                self.assertEqual(
                    client.post(
                        f"/investigations/{inv_failed.investigation_id}/sandcovery/execute",
                        json={"manifest": req_f.manifest.model_dump(mode="json")},
                    ).status_code,
                    409,
                )

                # COMPLETED investigation rejected by orchestrator & API (409).
                inv_done = _new_investigation(foundation)
                human_ev = foundation.human_review.record_decision(
                    HumanReviewDecision(
                        investigation_id=inv_done.investigation_id,
                        reviewer_identity="verified-reviewer",
                        decision=HumanReviewOutcome.APPROVED,
                        comments="Verified complete",
                    )
                )
                val_rep = foundation.validate(
                    ValidationRequest(
                        investigation_id=inv_done.investigation_id,
                        claims=(
                            MaterialClaim(
                                investigation_id=inv_done.investigation_id,
                                statement="Human-verified observation recorded.",
                                claim_type=ClaimType.OBSERVATION,
                                evidence_ids=(human_ev.evidence_id,),
                            ),
                        ),
                    )
                )
                snap_d = foundation.state.get(inv_done.investigation_id)
                for next_st in (
                    InvestigationStatus.PLANNED,
                    InvestigationStatus.EXECUTING,
                    InvestigationStatus.VERIFYING,
                    InvestigationStatus.AUDITING,
                    InvestigationStatus.AWAITING_HUMAN_REVIEW,
                ):
                    snap_d = foundation.state.transition(
                        InvestigationTransitionRequest(
                            investigation_id=inv_done.investigation_id,
                            expected_state=snap_d.investigation.status,
                            expected_version=snap_d.version,
                            next_state=next_st,
                            actor="test-orchestrator",
                            actor_type=AuditActorType.SYSTEM,
                            reason=f"Advance to {next_st.value}",
                        )
                    )
                foundation.state.transition(
                    InvestigationTransitionRequest(
                        investigation_id=inv_done.investigation_id,
                        expected_state=snap_d.investigation.status,
                        expected_version=snap_d.version,
                        next_state=InvestigationStatus.COMPLETED,
                        actor="verified-reviewer",
                        actor_type=AuditActorType.HUMAN,
                        reason="Completed state check",
                        validation_evidence_id=val_rep.validation_evidence_id,
                        human_review_evidence_id=human_ev.evidence_id,
                    )
                )
                req_d = SandcoveryRemoteExecutionRequest(
                    investigation_id=inv_done.investigation_id,
                    manifest=_sample_manifest(inv_done.investigation_id),
                )
                with self.assertRaises(RemoteWorkloadExecutionError) as orch_done_err:
                    orchestrator.execute_remote_manifest_workload(req_d, require_human_approval=False)
                self.assertEqual(orch_done_err.exception.error.code, "SANDCOVERY.TERMINAL_OR_CANCELLED")
                self.assertEqual(
                    client.post(
                        f"/investigations/{inv_done.investigation_id}/sandcovery/execute",
                        json={"manifest": req_d.manifest.model_dump(mode="json")},
                    ).status_code,
                    409,
                )
                self.assertEqual(estimate_calls, calls_before_terminal)

    def _runner_factory(self, handler, tmpdir: str):
        return lambda **kw: SandcoveryExecutionService(
            api_key="ak_test_key",
            transport=httpx.MockTransport(handler),
            execution_log_path=Path(tmpdir) / "sc_cost.jsonl",
            poll_interval_seconds=0,
            **kw,
        )


class SandcoveryPhase5LiveOptInTests(unittest.TestCase):
    @unittest.skipIf(LIVE_SKIP_REASON is not None, LIVE_SKIP_REASON or "Live Phase 5 Sandcovery disabled.")
    def test_live_phase5_small_manifest_upload_exec_download_cleanup(self) -> None:
        summary = run_phase5_demonstration(
            live_wellknown=True,
            live_sandcovery=True,
            approve_live_spend=True,
        )
        self.assertEqual(summary["sandcovery"]["comparison"]["outcome"], "EXACT_MATCH")
        self.assertEqual(summary["sandcovery"]["cleanup_status"], "succeeded")


if __name__ == "__main__":
    unittest.main()
