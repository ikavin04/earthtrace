"""Reproducible Phase 5 EarthTrace + Wellknown + Sandcovery demonstration runner.

Defaults to zero-credit offline simulation using ``httpx.MockTransport`` so
ordinary execution never consumes Sandcovery credits. Explicit opt-in flags enable
read-only Wellknown network discovery (``--live-wellknown``) or operator-approved
live Sandcovery execution (``--live-sandcovery --approve-live-spend``).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4

import httpx

from agents.base import AgentExecutionContext
from agents.investigation_orchestrator import InvestigationOrchestrator
from satellite.remote_manifest_workload import canonical_json_bytes, evaluate_manifest_bytes
from satellite.sandcovery_runner import SandcoveryExecutionService
from services.foundation import EarthTraceFoundation
from services.wellknown import (
    DEFAULT_INVESTIGATION_CAPABILITY_NEEDS,
    WellknownClient,
)
from shared.contracts import (
    ApprovalDecision,
    AreaOfInterest,
    DataDesignation,
    InvestigationCreateInput,
    InvestigationScope,
    RemoteExecutionManifest,
    RemoteManifestItem,
    SandcoveryRemoteExecutionRequest,
)


def _offline_wellknown_transport() -> httpx.MockTransport:
    records = {
        "environmental_document_research": (
            "ag_demo_env_docs",
            "env-records-mcp",
            "Environmental Records Search MCP",
            "https://registry.example.org/mcp/env-records",
        ),
        "geospatial_satellite_analysis": (
            "ag_demo_geo",
            "geo-telemetry-mcp",
            "Satellite & Geospatial Telemetry MCP",
            "https://mcp.example.org/geo",
        ),
        "web_research_mcp": (
            "ag_demo_web",
            "source-citations-mcp",
            "Verified Source Research MCP",
            "https://mcp.example.org/research",
        ),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/resolve"):
            payload = json.loads(request.content.decode("utf-8"))
            need = payload.get("need", "")
            if "permit" in need or "regulatory" in need or "environmental" in need:
                key = "environmental_document_research"
            elif "satellite" in need or "geospatial" in need:
                key = "geospatial_satellite_analysis"
            else:
                key = "web_research_mcp"
            aid, handle, name, endpoint = records[key]
            hit = {
                "id": aid,
                "handle": handle,
                "name": name,
                "kind": "mcp_server",
                "summary": f"Offline demonstration stub for {need}.",
                "publisherName": "example.org",
                "protocols": ["mcp"],
                "categories": ["data"],
                "status": "live",
                "statusReason": "Mock transport demonstration.",
                "lastObservedOkAt": "2026-12-12T10:00:00Z",
                "claimVerified": False,
                "primaryEndpointUrl": endpoint,
                "capabilities": [
                    {"slug": "data.research", "name": "Data Research", "confidence": 0.9, "provenance": "derived"}
                ],
                "score": 0.91,
                "signals": {"lexical": 0.9, "availability": 1.0, "verification": 0.0},
                "callable": True,
            }
            return httpx.Response(
                200,
                json={
                    "need": need,
                    "recommendation": {
                        "agent": handle,
                        "id": aid,
                        "endpoint": endpoint,
                        "confidence": "observed",
                        "basis": "Mock observed liveness for offline demonstration.",
                    },
                    "candidates": [hit],
                    "relaxedConstraints": [],
                },
            )
        if request.method == "GET" and "/agents/" in request.url.path and request.url.path.endswith("/status"):
            seg = request.url.path.split("/agents/", 1)[1].split("/", 1)[0]
            return httpx.Response(
                200,
                json={
                    "id": seg,
                    "handle": seg,
                    "status": "live",
                    "statusReason": "Mock availability probe healthy.",
                    "lastOkAt": "2026-12-12T10:00:00Z",
                    "lastProbedAt": "2026-12-12T10:00:00Z",
                    "reliability": {"uptime": 1.0},
                    "receipts": {},
                    "observations": [],
                },
            )
        if request.method == "GET" and "/agents/" in request.url.path:
            seg = request.url.path.split("/agents/", 1)[1]
            return httpx.Response(
                200,
                json={
                    "id": seg,
                    "handle": seg,
                    "kind": "mcp_server",
                    "declared": {"name": seg, "protocols": ["mcp"]},
                    "derived": {"capabilities": ["data.research"]},
                    "observed": {"status": "live"},
                },
            )
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "Unknown route"}})

    return httpx.MockTransport(handler)


def _offline_sandcovery_transport() -> httpx.MockTransport:
    workspace: dict[str, bytes] = {}
    state = {"status": "running"}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/estimates"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "capacity": ["free"],
                            "hourly_micro_usd": 12000,
                            "provider": "ec2",
                            "rate_card_version": "2026-12",
                            "slug": "ec2/2x4",
                            "ttl_micro_usd": 600,
                        }
                    ]
                },
            )
        if request.method == "POST" and path.endswith("/sandboxes"):
            return httpx.Response(
                201,
                json={"id": "sbx_demo_offline", "status": "running", "provider": "ec2", "slug": "ec2/2x4"},
            )
        if request.method == "GET" and path.endswith("/files/content"):
            target = request.url.params.get("path", "")
            if target not in workspace:
                return httpx.Response(404, json={"error": "not_found", "message": "File missing."})
            return httpx.Response(200, content=workspace[target])
        if request.method == "PUT" and path.endswith("/files/content"):
            target = request.url.params.get("path", "")
            workspace[target] = request.content
            return httpx.Response(200, json={"path": target, "size_bytes": len(request.content)})
        if request.method == "DELETE" and path.endswith("/files/content"):
            target = request.url.params.get("path", "")
            workspace.pop(target, None)
            return httpx.Response(200, json={})
        if request.method == "GET" and path.endswith("/files"):
            entries = [
                {
                    "name": Path(k).name,
                    "path": k,
                    "type": "file",
                    "size_bytes": len(v),
                    "modified_at": "2026-12-12T10:00:00Z",
                }
                for k, v in workspace.items()
            ]
            return httpx.Response(200, json={"path": "/workspace", "entries": entries})
        if request.method == "POST" and path.endswith("/exec"):
            manifest_bytes = workspace.get("/workspace/manifest.json", b"")
            envelope, output_bytes = evaluate_manifest_bytes(manifest_bytes)
            workspace["/workspace/output.json"] = output_bytes
            return httpx.Response(
                200,
                json={
                    "exit_code": 0,
                    "stdout": json.dumps(envelope),
                    "stderr": "",
                    "duration_ms": 120,
                },
            )
        if request.method == "DELETE" and "/sandboxes/" in path:
            state["status"] = "destroyed"
            return httpx.Response(
                200,
                json={"id": "sbx_demo_offline", "status": "destroyed", "provider": "ec2", "slug": "ec2/2x4"},
            )
        if request.method == "GET" and "/sandboxes/" in path:
            return httpx.Response(
                200,
                json={"id": "sbx_demo_offline", "status": state["status"], "provider": "ec2", "slug": "ec2/2x4"},
            )
        return httpx.Response(404, json={"error": "not_found", "message": "Unhandled mock path."})

    return httpx.MockTransport(handler)


def run_phase5_demonstration(
    *,
    live_wellknown: bool = False,
    live_sandcovery: bool = False,
    approve_live_spend: bool = False,
    database_path: str | Path | None = None,
) -> dict[str, object]:
    """Execute the 12-step Phase 5 demonstration and return a structured summary."""
    if live_sandcovery and not approve_live_spend:
        raise PermissionError(
            "Live Sandcovery execution requires explicit --approve-live-spend authorization."
        )
    if live_sandcovery and not os.getenv("SANDCOVERY_API_KEY", "").strip():
        raise RuntimeError("Missing SANDCOVERY_API_KEY for live Sandcovery demonstration.")

    wk_transport = None if live_wellknown else _offline_wellknown_transport()
    sc_transport = None if live_sandcovery else _offline_sandcovery_transport()

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(database_path) if database_path else Path(tmpdir) / "phase5-demo.sqlite3"
        wk_factory = lambda: WellknownClient(transport=wk_transport)
        if live_sandcovery:
            sc_factory = lambda **kw: SandcoveryExecutionService(
                execution_log_path=Path(tmpdir) / "sandcovery-demo.jsonl",
                **kw,
            )
        else:
            sc_factory = lambda **kw: SandcoveryExecutionService(
                api_key="demo-offline-key",
                transport=sc_transport,
                execution_log_path=Path(tmpdir) / "sandcovery-demo.jsonl",
                poll_interval_seconds=0,
                **kw,
            )

        with EarthTraceFoundation(
            db_path,
            reviewer_authenticator=lambda identity: identity == "demo-human-reviewer",
            wellknown_client_factory=wk_factory,
            sandcovery_runner_factory=sc_factory,
        ) as foundation:
            investigation = foundation.create_investigation(
                InvestigationCreateInput(
                    created_by="phase5-demo-operator",
                    scope=InvestigationScope(
                        title="Phase 5 External Research Discovery & Verifiable Workload Demo",
                        description=(
                            "Discover candidate MCP/agent research tools via Wellknown and verify "
                            "deterministic manifest computation in Sandcovery vs local runtime."
                        ),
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
                    wellknown_service=foundation.wellknown,
                    sandcovery_service=foundation.sandcovery,
                )
            )

            wellknown_result = orchestrator.discover_external_capabilities(
                investigation.investigation_id,
                queries=DEFAULT_INVESTIGATION_CAPABILITY_NEEDS,
                verify_top_status=True,
            )

            sample_payload = b'{"source":"phase5-demo","status":"synthetic-artifact"}\n'
            manifest = RemoteExecutionManifest(
                investigation_id=investigation.investigation_id,
                data_designation=DataDesignation.SYNTHETIC,
                threshold=0.25,
                items=(
                    RemoteManifestItem(
                        item_id="obs-a",
                        evidence_type="OBS",
                        sha256=hashlib.sha256(sample_payload).hexdigest(),
                        byte_size=len(sample_payload),
                        metric_value=0.42,
                        valid=True,
                    ),
                    RemoteManifestItem(
                        item_id="obs-b",
                        evidence_type="OBS",
                        sha256=hashlib.sha256(b"item-b").hexdigest(),
                        byte_size=6,
                        metric_value=0.10,
                        valid=True,
                    ),
                ),
            )
            remote_request = SandcoveryRemoteExecutionRequest(
                investigation_id=investigation.investigation_id,
                manifest=manifest,
                slug="ec2/2x4",
                ttl_seconds=120,
                execution_timeout_seconds=120,
                idempotency_key=f"demo-{uuid4()}",
            )
            action = foundation.sandcovery.build_approval_action(remote_request)
            approval = foundation.approvals.record_reviewer_decision(
                action=action,
                decision=ApprovalDecision.APPROVED,
                reviewer_identity="demo-human-reviewer",
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
            )
            approved_request = remote_request.model_copy(
                update={
                    "approval_id": approval.approval_id,
                    "action_id": action.action_id,
                }
            )
            sandcovery_report = orchestrator.execute_remote_manifest_workload(
                approved_request,
                require_human_approval=True,
            )

            ledger_records = foundation.ledger.list_for_investigation(investigation.investigation_id)
            audit_events = foundation.audit.list_for_investigation(investigation.investigation_id)
            return {
                "mode": {
                    "live_wellknown": live_wellknown,
                    "live_sandcovery": live_sandcovery,
                },
                "investigation_id": str(investigation.investigation_id),
                "wellknown": wellknown_result.model_dump(mode="json"),
                "sandcovery": sandcovery_report.model_dump(mode="json"),
                "ledger_evidence_count": len(ledger_records),
                "audit_event_count": len(audit_events),
                "human_explanation": (
                    f"Discovered {len(wellknown_result.recommendations)} capability recommendations via Wellknown "
                    "(untrusted until human review; auto_executed=False) and verified deterministic manifest "
                    f"workload in Sandcovery sandbox {sandcovery_report.sandbox_id} "
                    f"({sandcovery_report.comparison.outcome.value}; cleanup={sandcovery_report.cleanup_status})."
                ),
            }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live-wellknown",
        action="store_true",
        help="Perform anonymous read-only requests against https://wellknown.network/api/v1.",
    )
    parser.add_argument(
        "--live-sandcovery",
        action="store_true",
        help="Run a live Sandcovery workload (requires --approve-live-spend and SANDCOVERY_API_KEY).",
    )
    parser.add_argument(
        "--approve-live-spend",
        action="store_true",
        help="Explicit operator authorization to reserve/spend Sandcovery capacity.",
    )
    args = parser.parse_args(argv)
    summary = run_phase5_demonstration(
        live_wellknown=args.live_wellknown,
        live_sandcovery=args.live_sandcovery,
        approve_live_spend=args.approve_live_spend,
    )
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
