"""Phase 3 tests: all nine specialist responsibilities, LangGraph orchestration, and Skeptical Auditor."""

import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from agents import (
    AgentExecutionContext,
    InvestigationOrchestrator,
    JurisdictionDirectoryResult,
    RetrievedOfficialDocument,
    run_skeptical_evidence_auditor,
)
from services.foundation import EarthTraceFoundation
from shared.contracts import (
    AgentResponsibility,
    AlternativeCategory,
    ApprovalDecision,
    AreaOfInterest,
    AuditActorType,
    AuditEventType,
    AuditObjectionSeverity,
    BoundaryRelation,
    CautiousConclusionCategory,
    ClaimType,
    DataDesignation,
    EnvironmentalContextSignal,
    EvidenceRecord,
    EvidenceType,
    EvidenceVerificationStatus,
    HumanReviewDecision,
    HumanReviewOutcome,
    InvestigationCreateInput,
    InvestigationScope,
    InvestigationStatus,
    InvestigationTransitionRequest,
    InvestigationWorkflowRequest,
    MaterialClaim,
    ObjectionResolutionStatus,
    PublicRecordsRequestDraft,
    SatelliteSearchRequest,
    SkepticalAuditInput,
    SourceProvenance,
    ValidationRequest,
    ValidationStatus,
)
from tests.test_satellite_processing import SyntheticRasterFixture


NOW = datetime(2025, 6, 1, tzinfo=timezone.utc)


def _aoi() -> AreaOfInterest:
    return AreaOfInterest(
        geometry_type="BoundingBox",
        coordinates=[500000.0, 0.0, 500040.0, 40.0],
        coordinate_reference_system="EPSG:32643",
    )


def _make_fake_provider_and_retriever(fixture: SyntheticRasterFixture):
    class FakeProvider:
        def search(self, _request):
            return (fixture.pair.earlier, fixture.pair.later)

        def close(self):
            return None

    class FakeRetriever:
        def __init__(self, *, data_directory, **_kwargs):
            self.data_directory = Path(data_directory)
            self.assets = {
                (str(asset.observation.observation_id), asset.band): asset
                for asset in fixture.assets
            }

        def retrieve(self, observation, band, _request, *, run_id):
            asset = self.assets[(str(observation.observation_id), band)]
            target = (
                self.data_directory
                / run_id
                / str(observation.observation_id)
                / f"{band}.tif"
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(asset.path, target)
            return asset.__class__(
                observation=asset.observation,
                band=asset.band,
                retrieved_at=asset.retrieved_at,
                path=target,
                sha256=asset.sha256,
                byte_size=target.stat().st_size,
                crs=asset.crs,
                width=asset.width,
                height=asset.height,
                transform=asset.transform,
                nodata=asset.nodata,
                scales=asset.scales,
                offsets=asset.offsets,
            )

        def close(self):
            return None

    return FakeProvider, FakeRetriever


class FakeJurisdictionAdapter:
    def lookup(self, area_of_interest, *, investigation_id):
        return JurisdictionDirectoryResult(
            country="Exampleland",
            administrative_area="Test Forest District",
            authorities=(
                {
                    "name": "Exampleland Ministry of Environment",
                    "role_description": "Issues forestry and land-clearing permits.",
                    "official_url": "https://environment.example.gov/permits",
                    "public_record_system": "Public Permit Portal",
                    "publicly_accessible": True,
                },
            ),
            environmental_agencies=("Exampleland Ministry of Environment",),
            public_record_systems=("https://environment.example.gov/permits",),
            source_urls=("https://environment.example.gov/jurisdiction",),
            verified=True,
        )


class Phase3WorkflowTests(unittest.TestCase):
    def _build_context(
        self,
        foundation: EarthTraceFoundation,
        data_dir: Path,
        fixture: SyntheticRasterFixture,
        *,
        records_adapter=None,
        jurisdiction_adapter=None,
        provider_factory=None,
    ) -> AgentExecutionContext:
        fake_provider, fake_retriever = _make_fake_provider_and_retriever(fixture)
        return AgentExecutionContext(
            database=foundation.database,
            ledger=foundation.ledger,
            audit=foundation.audit,
            state=foundation.state,
            approvals=foundation.approvals,
            human_review=foundation.human_review,
            validator=foundation.validator,
            reliability=foundation.reliability,
            security=foundation.security,
            data_directory=data_dir,
            provider_factory=provider_factory or fake_provider,
            retriever_factory=fake_retriever,
            jurisdiction_adapter=jurisdiction_adapter,
            records_adapter=records_adapter,
        )

    def test_contracts_enforce_draft_only_and_raw_auditor_inputs(self) -> None:
        with self.assertRaises(ValidationError):
            PublicRecordsRequestDraft(
                target_authority="Agency",
                country="Country",
                administrative_area="Region",
                requested_documents=("Permit A",),
                justification="Need permit.",
                missing_evidence_ids=(uuid4(),),
                draft_text="Draft",
                requires_human_approval=True,
                submitted=True,
                proposed_action=EarthTraceFoundation(":memory:").approvals.create_action(
                    investigation_id=uuid4(),
                    action_type="submit",
                    canonical_parameters={},
                ),
                evidence_id=uuid4(),
            )
        with self.assertRaises(ValidationError):
            SkepticalAuditInput(
                investigation_id=uuid4(),
                original_evidence_records=(),
            )

    def test_full_vertical_slice_langgraph_orchestration_and_human_completion(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = SyntheticRasterFixture(root / "synthetic")
            with EarthTraceFoundation(
                root / "earthtrace.sqlite3",
                reviewer_authenticator=lambda identity: identity == "verified-reviewer",
            ) as foundation:
                inv = foundation.create_investigation(
                    InvestigationCreateInput(
                        scope=InvestigationScope(
                            title="Phase 3 vertical slice",
                            description="Full 9-role LangGraph orchestration test with synthetic raster.",
                            area_of_interest=_aoi(),
                        ),
                        created_by="operator",
                    )
                )

                class MissingRecordsAdapter:
                    def search_records(self, **_kwargs):
                        return ()

                ctx = self._build_context(
                    foundation,
                    root / "runs",
                    fixture,
                    jurisdiction_adapter=FakeJurisdictionAdapter(),
                    records_adapter=MissingRecordsAdapter(),
                )
                orchestrator = InvestigationOrchestrator(ctx)
                sat_req = SatelliteSearchRequest(
                    investigation_id=inv.investigation_id,
                    area_of_interest=_aoi(),
                    start_date=datetime(2021, 1, 1, tzinfo=timezone.utc),
                    end_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
                    ndvi_change_threshold=0.15,
                    require_cloud_mask=True,
                )
                wf_req = InvestigationWorkflowRequest(
                    investigation_id=inv.investigation_id,
                    satellite_request=sat_req,
                    context_signals=(
                        EnvironmentalContextSignal(
                            signal_type=AlternativeCategory.FIRE,
                            source="Public Fire Archive (mocked)",
                            source_url="https://firms.example.org/events/1",
                            observed_at=datetime(2022, 6, 15, tzinfo=timezone.utc),
                            distance_km=1.2,
                            summary="Nearby thermal anomaly detected 1.2 km from AOI.",
                        ),
                    ),
                    data_designation=DataDesignation.SYNTHETIC,
                    idempotency_key=f"wf-{inv.investigation_id}",
                )
                result = orchestrator.run(wf_req)

                # All 9 specialist roles participated in the workflow.
                self.assertEqual(len(result.plan), 8)
                self.assertIn("plan", result.agent_outputs)
                self.assertIn("satellite_intelligence", result.agent_outputs)
                self.assertIn("change_detection", result.agent_outputs)
                self.assertIn("jurisdiction_intelligence", result.agent_outputs)
                self.assertIn("environmental_records", result.agent_outputs)
                self.assertIn("environmental_alternatives", result.agent_outputs)
                self.assertIn("public_records_preparation", result.agent_outputs)
                self.assertIn("skeptical_evidence_auditor", result.agent_outputs)
                self.assertIn("investigation_report_and_action_planner", result.agent_outputs)

                # Parallel discovery group declared for satellite & jurisdiction.
                parallel_steps = [
                    s.step_name for s in result.plan if s.parallel_group == "discovery"
                ]
                self.assertEqual(
                    set(parallel_steps),
                    {"satellite_intelligence", "jurisdiction_intelligence"},
                )

                # Agent workflow must stop at AWAITING_HUMAN_REVIEW, never COMPLETED.
                self.assertEqual(result.final_state, InvestigationStatus.AWAITING_HUMAN_REVIEW)
                self.assertIsNotNone(result.satellite_analysis)
                self.assertEqual(result.satellite_analysis.valid_pixels, 11)
                self.assertGreaterEqual(len(result.hypotheses), 4)
                self.assertEqual(len(result.public_record_drafts), 1)
                self.assertFalse(result.public_record_drafts[0].submitted)
                self.assertTrue(result.public_record_drafts[0].requires_human_approval)
                self.assertIsNotNone(result.report)
                self.assertFalse(result.report.is_finalizable)
                self.assertIn(
                    result.report.cautious_conclusion,
                    tuple(CautiousConclusionCategory),
                )

                # All 17 report sections are populated and every material claim has evidence IDs.
                sections_dict = result.report.sections.model_dump()
                self.assertEqual(len(sections_dict), 17)
                self.assertTrue(all(bool(v.strip()) for v in sections_dict.values()))
                self.assertTrue(
                    all(len(c.evidence_ids) >= 1 for c in result.report.material_claims)
                )

                # Checkpoint persisted in SQLite.
                checkpoint = orchestrator.get_checkpoint(inv.investigation_id)
                self.assertIsNotNone(checkpoint)
                self.assertEqual(checkpoint["status"], "AWAITING_HUMAN_REVIEW")

                # Idempotent replay returns identical result without re-running.
                replayed = orchestrator.run(wf_req)
                self.assertEqual(replayed.run_id, result.run_id)

                # Unverified agent outputs must not pass factual validation without human review.
                self.assertEqual(result.validation_report.status, ValidationStatus.FAILED)

                # Complete via authenticated human review + post-review validation evidence.
                calc_id = result.agent_outputs["change_detection"].evidence_ids[0]
                review = foundation.human_review.record_decision(
                    HumanReviewDecision(
                        investigation_id=inv.investigation_id,
                        reviewer_identity="verified-reviewer",
                        decision=HumanReviewOutcome.APPROVED,
                        related_evidence_ids=(calc_id,),
                        comments="Reviewed synthetic vertical slice outputs.",
                    )
                )
                post_review_validation = foundation.validate(
                    ValidationRequest(
                        investigation_id=inv.investigation_id,
                        claims=(
                            MaterialClaim(
                                investigation_id=inv.investigation_id,
                                statement="Human-reviewed calculation and observation evidence.",
                                claim_type=ClaimType.CALCULATION,
                                evidence_ids=(calc_id, review.evidence_id),
                            ),
                        ),
                    )
                )
                self.assertEqual(post_review_validation.status, ValidationStatus.PASSED)
                snap = foundation.state.get(inv.investigation_id)
                completed = foundation.state.transition(
                    InvestigationTransitionRequest(
                        investigation_id=inv.investigation_id,
                        expected_state=snap.investigation.status,
                        expected_version=snap.version,
                        next_state=InvestigationStatus.COMPLETED,
                        actor="verified-reviewer",
                        actor_type=AuditActorType.HUMAN,
                        reason="Authenticated human review completed.",
                        validation_evidence_id=post_review_validation.validation_evidence_id,
                        human_review_evidence_id=review.evidence_id,
                    )
                )
                self.assertEqual(completed.investigation.status, InvestigationStatus.COMPLETED)

    def test_partial_success_preserved_when_satellite_provider_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = SyntheticRasterFixture(root / "synthetic")
            with EarthTraceFoundation(root / "partial.sqlite3") as foundation:
                inv = foundation.create_investigation(
                    InvestigationCreateInput(
                        scope=InvestigationScope(
                            title="Partial failure test",
                            description="Preserve jurisdiction/records when satellite fails.",
                            area_of_interest=_aoi(),
                        ),
                        created_by="operator",
                    )
                )

                class BrokenProvider:
                    def search(self, _req):
                        raise RuntimeError("Upstream STAC unavailable")

                    def close(self):
                        return None

                ctx = self._build_context(
                    foundation,
                    root / "runs",
                    fixture,
                    jurisdiction_adapter=FakeJurisdictionAdapter(),
                    provider_factory=BrokenProvider,
                )
                ctx.retry_policy = ctx.retry_policy.model_copy(
                    update={"max_attempts": 1}
                )
                orchestrator = InvestigationOrchestrator(ctx)
                result = orchestrator.run(
                    InvestigationWorkflowRequest(
                        investigation_id=inv.investigation_id,
                        satellite_request=SatelliteSearchRequest(
                            investigation_id=inv.investigation_id,
                            area_of_interest=_aoi(),
                            start_date=datetime(2021, 1, 1, tzinfo=timezone.utc),
                            end_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
                        ),
                        data_designation=DataDesignation.SYNTHETIC,
                    )
                )
                self.assertTrue(result.partial_success)
                self.assertIn("satellite_intelligence", result.failed_nodes)
                self.assertIn("jurisdiction_intelligence", result.completed_nodes)
                self.assertIn("public_records_preparation", result.completed_nodes)
                self.assertIsNotNone(result.report)
                self.assertEqual(
                    result.report.cautious_conclusion,
                    CautiousConclusionCategory.INSUFFICIENT_EVIDENCE,
                )

    def test_approval_gate_and_cancellation_halt_execution(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = SyntheticRasterFixture(root / "synthetic")
            with EarthTraceFoundation(
                root / "gate.sqlite3",
                reviewer_authenticator=lambda identity: identity == "auth-reviewer",
            ) as foundation:
                inv = foundation.create_investigation(
                    InvestigationCreateInput(
                        scope=InvestigationScope(
                            title="Gate & cancel test",
                            description="Verify approval gate and cancellation.",
                            area_of_interest=_aoi(),
                        ),
                        created_by="operator",
                    )
                )
                ctx = self._build_context(foundation, root / "runs", fixture)
                orchestrator = InvestigationOrchestrator(ctx)
                sat_req = SatelliteSearchRequest(
                    investigation_id=inv.investigation_id,
                    area_of_interest=_aoi(),
                    start_date=datetime(2021, 1, 1, tzinfo=timezone.utc),
                    end_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
                )
                # Missing approval blocks execution in AWAITING_APPROVAL.
                blocked = orchestrator.run(
                    InvestigationWorkflowRequest(
                        investigation_id=inv.investigation_id,
                        satellite_request=sat_req,
                        require_human_approval_for_action=True,
                    )
                )
                self.assertEqual(blocked.final_state, InvestigationStatus.AWAITING_APPROVAL)
                self.assertEqual(foundation.ledger.list_for_investigation(inv.investigation_id), ())

                # Cancel and confirm re-run stays cancelled.
                orchestrator.cancel(
                    inv.investigation_id,
                    actor="operator",
                    reason="Stop investigation.",
                )
                cancelled_res = orchestrator.run(
                    InvestigationWorkflowRequest(
                        investigation_id=inv.investigation_id,
                        satellite_request=sat_req,
                    )
                )
                self.assertTrue(cancelled_res.cancelled)
                self.assertEqual(cancelled_res.final_state, InvestigationStatus.CANCELLED)

    def test_boundary_comparison_detects_outside_and_contradictory_documents(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = SyntheticRasterFixture(root / "synthetic")
            with EarthTraceFoundation(root / "docs.sqlite3") as foundation:
                inv = foundation.create_investigation(
                    InvestigationCreateInput(
                        scope=InvestigationScope(
                            title="Boundary contradiction test",
                            description="Verify document boundary mismatch and contradiction detection.",
                            area_of_interest=_aoi(),
                        ),
                        created_by="test",
                    )
                )

                class ConflictingRecordsAdapter:
                    def search_records(self, **_kwargs):
                        return (
                            RetrievedOfficialDocument(
                                document_id="DOC-1",
                                title="Permit 1",
                                authority="Forest Agency",
                                source_url="https://records.example.gov/doc1",
                                publication_date=NOW,
                                retrieval_date=NOW,
                                page_numbers=(1, 2),
                                exact_quotations=("Authorized area covers 500000..500040.",),
                                raw_text="Authorized parcel coordinates.",
                                media_type="application/pdf",
                                project_boundary=_aoi(),
                            ),
                            RetrievedOfficialDocument(
                                document_id="DOC-2",
                                title="Permit 2 (Outside)",
                                authority="Forest Agency",
                                source_url="https://records.example.gov/doc2",
                                publication_date=NOW,
                                retrieval_date=NOW,
                                page_numbers=(4,),
                                exact_quotations=("Authorized parcel is 600000..600100.",),
                                raw_text="Different parcel coordinates.",
                                media_type="application/pdf",
                                project_boundary=AreaOfInterest(
                                    geometry_type="BoundingBox",
                                    coordinates=[600000.0, 0.0, 600100.0, 100.0],
                                    coordinate_reference_system="EPSG:32643",
                                ),
                                contradicts_document_id="DOC-1",
                            ),
                        )

                ctx = self._build_context(
                    foundation,
                    root / "runs",
                    fixture,
                    jurisdiction_adapter=FakeJurisdictionAdapter(),
                    records_adapter=ConflictingRecordsAdapter(),
                )
                orchestrator = InvestigationOrchestrator(ctx)
                res = orchestrator.run(
                    InvestigationWorkflowRequest(
                        investigation_id=inv.investigation_id,
                        satellite_request=SatelliteSearchRequest(
                            investigation_id=inv.investigation_id,
                            area_of_interest=_aoi(),
                            start_date=datetime(2021, 1, 1, tzinfo=timezone.utc),
                            end_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
                            ndvi_change_threshold=0.15,
                        ),
                    )
                )
                self.assertEqual(len(res.documents), 2)
                self.assertEqual(
                    res.documents[0].boundary_comparison,
                    BoundaryRelation.INSIDE_DOCUMENTED_BOUNDARY,
                )
                self.assertEqual(
                    res.documents[1].boundary_comparison,
                    BoundaryRelation.OUTSIDE_DOCUMENTED_BOUNDARY,
                )
                self.assertTrue(len(res.report.unresolved_conflicts) >= 1)
                self.assertEqual(
                    res.report.cautious_conclusion,
                    CautiousConclusionCategory.CHANGE_OUTSIDE_DOCUMENTED_BOUNDARY_REFER_FOR_REVIEW,
                )

    def test_bounded_auditor_correction_loop_terminates_and_escalates(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = SyntheticRasterFixture(root / "synthetic")
            with EarthTraceFoundation(root / "loop.sqlite3") as foundation:
                inv = foundation.create_investigation(
                    InvestigationCreateInput(
                        scope=InvestigationScope(
                            title="Bounded correction loop test",
                            description="Verify LangGraph auditor loop terminates at correction_max_iterations.",
                            area_of_interest=_aoi(),
                        ),
                        created_by="test",
                    )
                )
                ctx = self._build_context(foundation, root / "runs", fixture)
                orchestrator = InvestigationOrchestrator(ctx)
                # Deliberately false metric forces NEEDS_ADDITIONAL_EVIDENCE -> bounded correction loop.
                res = orchestrator.run(
                    InvestigationWorkflowRequest(
                        investigation_id=inv.investigation_id,
                        satellite_request=SatelliteSearchRequest(
                            investigation_id=inv.investigation_id,
                            area_of_interest=_aoi(),
                            start_date=datetime(2021, 1, 1, tzinfo=timezone.utc),
                            end_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
                            ndvi_change_threshold=0.15,
                        ),
                        proposed_claims=(
                            MaterialClaim(
                                investigation_id=inv.investigation_id,
                                statement="Fire definitely caused the change.",
                                claim_type=ClaimType.FIRE_CAUSATION,
                                evidence_ids=(),
                            ),
                        ),
                        correction_max_iterations=1,
                    )
                )
                self.assertEqual(res.correction_iterations, 1)
                self.assertIn("correction_iteration_1", res.completed_nodes)
                self.assertEqual(res.final_state, InvestigationStatus.AWAITING_HUMAN_REVIEW)
                self.assertTrue(res.report is not None and not res.report.is_finalizable)
                self.assertTrue(
                    any(
                        o.resolution_status == ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW
                        for o in res.objections
                    )
                )


class SkepticalAuditorAdversarialTests(unittest.TestCase):
    def test_auditor_challenges_bad_math_conflicts_causal_legal_and_missing_claims(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with EarthTraceFoundation(root / "auditor.sqlite3") as foundation:
                inv = foundation.create_investigation(
                    InvestigationCreateInput(
                        scope=InvestigationScope(
                            title="Adversarial auditor test",
                            description="Challenge deliberately incorrect calculations and unsupported claims.",
                            area_of_interest=_aoi(),
                        ),
                        created_by="test",
                    )
                )
                obs = EvidenceRecord(
                    investigation_id=inv.investigation_id,
                    evidence_type=EvidenceType.OBS,
                    provenance=SourceProvenance(
                        source="Test STAC",
                        source_url="https://example.org/obs.tif",
                        retrieval_timestamp=NOW,
                        relevant_observation_date=NOW,
                    ),
                    observation_or_exact_text="Observation.",
                    verification_status=EvidenceVerificationStatus.VERIFIED,
                )
                # Deliberately wrong area_m2 (99999 instead of 2 * 100 = 200) and wrong percentage, plus UNAVAILABLE cloud mask.
                bad_calc = EvidenceRecord(
                    investigation_id=inv.investigation_id,
                    evidence_type=EvidenceType.CALC,
                    provenance=SourceProvenance(
                        source="Faulty calculator",
                        source_file_reference="calc.tif",
                        retrieval_timestamp=NOW,
                    ),
                    observation_or_exact_text="Faulty area calc.",
                    method_and_parameters={
                        "processing_parameters": {"pixel_area_m2": 100.0}
                    },
                    structured_result={
                        "valid_pixels": 10,
                        "potentially_changed_pixels": 2,
                        "potential_change_area_m2": 99999.0,
                        "percent_valid_area_affected": 95.0,
                        "cloud_mask_status": "UNAVAILABLE",
                    },
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                )
                doc1 = EvidenceRecord(
                    investigation_id=inv.investigation_id,
                    evidence_type=EvidenceType.DOC,
                    provenance=SourceProvenance(
                        source="Ministry A",
                        source_url="https://example.gov/doc1",
                        retrieval_timestamp=NOW,
                    ),
                    observation_or_exact_text="Permit boundary covers AOI.",
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                )
                conflict = EvidenceRecord(
                    investigation_id=inv.investigation_id,
                    evidence_type=EvidenceType.CONFLICT,
                    provenance=SourceProvenance(
                        source="Ministry B",
                        source_url="https://example.gov/doc2",
                        retrieval_timestamp=NOW,
                    ),
                    observation_or_exact_text="Conflicting permit boundary excludes AOI.",
                    verification_status=EvidenceVerificationStatus.CONTRADICTED,
                )
                missing = EvidenceRecord(
                    investigation_id=inv.investigation_id,
                    evidence_type=EvidenceType.MISSING,
                    provenance=SourceProvenance(
                        source="Records search",
                        source_file_reference="missing-permit",
                        retrieval_timestamp=NOW,
                    ),
                    observation_or_exact_text="Online permit unavailable.",
                    verification_status=EvidenceVerificationStatus.MISSING,
                )
                persisted = foundation.ledger.append_bundle(
                    (obs, bad_calc, doc1, conflict, missing)
                )
                ctx = AgentExecutionContext(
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
                )

                claims = (
                    MaterialClaim(
                        investigation_id=inv.investigation_id,
                        statement="The nearby fire definitely caused the forest clearing.",
                        claim_type=ClaimType.FIRE_CAUSATION,
                        evidence_ids=(obs.evidence_id,),
                    ),
                    MaterialClaim(
                        investigation_id=inv.investigation_id,
                        statement="This clearing is illegal and 100% certain.",
                        claim_type=ClaimType.LEGAL_CONCLUSION,
                        evidence_ids=(bad_calc.evidence_id,),
                    ),
                    MaterialClaim(
                        investigation_id=inv.investigation_id,
                        statement="No approval exists because none was found online.",
                        claim_type=ClaimType.NO_APPROVAL_EXISTS,
                        evidence_ids=(missing.evidence_id,),
                    ),
                    MaterialClaim(
                        investigation_id=inv.investigation_id,
                        statement="Metric mismatch claim.",
                        claim_type=ClaimType.CALCULATION,
                        evidence_ids=(bad_calc.evidence_id,),
                        metric_values={"potentially_changed_pixels": 5},
                    ),
                )

                audit_out = run_skeptical_evidence_auditor(
                    SkepticalAuditInput(
                        investigation_id=inv.investigation_id,
                        original_evidence_records=persisted,
                        claims=claims,
                        correction_iteration=0,
                    ),
                    ctx,
                    max_correction_iterations=2,
                )
                self.assertTrue(audit_out.blocks_final_report)
                reasons = " | ".join(o.reason for o in audit_out.objections)
                self.assertIn("does not match changed_pixels", reasons)
                self.assertIn("Reported percentage", reasons)
                self.assertIn("Cloud mask (SCL) was unavailable", reasons)
                self.assertIn("Unresolved contradiction", reasons)
                self.assertIn("does not prove causation", reasons)
                self.assertIn("Unsupported legal", reasons)
                self.assertIn("cannot prove absence of approval", reasons)
                self.assertIn("disagrees with original CALC ledger record", reasons)
                self.assertIn(
                    AgentResponsibility.CHANGE_DETECTION,
                    audit_out.routed_correction_roles,
                )

                # Reaching max_correction_iterations escalates instead of looping.
                escalated = run_skeptical_evidence_auditor(
                    SkepticalAuditInput(
                        investigation_id=inv.investigation_id,
                        original_evidence_records=persisted,
                        claims=claims,
                        correction_iteration=2,
                    ),
                    ctx,
                    max_correction_iterations=2,
                )
                self.assertEqual(
                    escalated.audit_outcome,
                    ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW,
                )
                self.assertEqual(escalated.routed_correction_roles, ())

    def test_auditor_does_not_fabricate_objections_on_clean_verified_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with EarthTraceFoundation(root / "clean.sqlite3") as foundation:
                inv = foundation.create_investigation(
                    InvestigationCreateInput(
                        scope=InvestigationScope(
                            title="Clean evidence test",
                            description="Auditor should accept well-supported cautious claims.",
                            area_of_interest=_aoi(),
                        ),
                        created_by="test",
                    )
                )
                obs = foundation.ledger.append(
                    EvidenceRecord(
                        investigation_id=inv.investigation_id,
                        evidence_type=EvidenceType.OBS,
                        provenance=SourceProvenance(
                            source="Earth Search",
                            source_url="https://example.org/clean.tif",
                            retrieval_timestamp=NOW,
                            relevant_observation_date=NOW,
                        ),
                        observation_or_exact_text="Verified clean Sentinel-2 observation.",
                        verification_status=EvidenceVerificationStatus.VERIFIED,
                    )
                )
                ctx = AgentExecutionContext(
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
                )
                out = run_skeptical_evidence_auditor(
                    SkepticalAuditInput(
                        investigation_id=inv.investigation_id,
                        original_evidence_records=(obs,),
                        claims=(
                            MaterialClaim(
                                investigation_id=inv.investigation_id,
                                statement="Satellite observation recorded for AOI.",
                                claim_type=ClaimType.OBSERVATION,
                                evidence_ids=(obs.evidence_id,),
                            ),
                        ),
                    ),
                    ctx,
                )
                self.assertFalse(out.blocks_final_report)
                self.assertEqual(out.objections, ())
                self.assertEqual(out.audit_outcome, ObjectionResolutionStatus.ACCEPTED)
