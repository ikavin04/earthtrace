"""Agent 9 — Investigation Report and Action Planner."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from services.provenance import resolve_investigation_provenance
from shared.contracts import (
    AgentOutputEnvelope,
    AgentResponsibility,
    AuditActorType,
    AuditEventType,
    AuditObjectionSeverity,
    BoundaryRelation,
    CautiousConclusionCategory,
    ClaimType,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    InvestigationReport,
    ReportBuildInput,
    ReportBuildOutput,
    ReportClaimEntry,
    ReportSections,
    SourceProvenance,
    StructuredFinding,
    ValidationStatus,
)

from .base import (
    AgentExecutionContext,
    build_agent_identity,
    build_execution_metadata,
    error_from_exception,
)


def run_investigation_report_planner(
    agent_input: ReportBuildInput,
    context: AgentExecutionContext,
) -> ReportBuildOutput:
    """Assemble an evidence-linked, 17-section report with cautious conclusions."""
    started_at = datetime.now(timezone.utc)
    identity = build_agent_identity(
        AgentResponsibility.INVESTIGATION_REPORT_AND_ACTION_PLANNER
    )
    investigation = agent_input.investigation
    investigation_id = investigation.investigation_id

    try:
        context.authorize_tool(
            role=AgentResponsibility.INVESTIGATION_REPORT_AND_ACTION_PLANNER,
            tool_name="ledger.read_evidence",
            investigation_id=investigation_id,
        )
        context.authorize_tool(
            role=AgentResponsibility.INVESTIGATION_REPORT_AND_ACTION_PLANNER,
            tool_name="report.draft",
            investigation_id=investigation_id,
        )
        persisted_records = context.ledger.list_for_investigation(investigation_id, limit=1000)
        records = persisted_records or agent_input.original_evidence_records
        by_type: dict[str, list[UUID]] = {t.value: [] for t in EvidenceType}
        by_id: dict[UUID, EvidenceRecord] = {}
        for rec in records:
            by_type[rec.evidence_type.value].append(rec.evidence_id)
            by_id[rec.evidence_id] = rec

        obs_records = [r for r in records if r.evidence_type == EvidenceType.OBS]
        calc_records = [r for r in records if r.evidence_type == EvidenceType.CALC]
        doc_records = [r for r in records if r.evidence_type == EvidenceType.DOC]
        hyp_records = [r for r in records if r.evidence_type == EvidenceType.HYP]
        missing_records = [r for r in records if r.evidence_type == EvidenceType.MISSING]
        conflict_records = [r for r in records if r.evidence_type == EvidenceType.CONFLICT]
        human_records = [r for r in records if r.evidence_type == EvidenceType.HUMAN]
        authoritative_provenance = resolve_investigation_provenance(records)

        conclusion = _determine_cautious_conclusion(
            agent_input=agent_input,
            obs_records=obs_records,
            calc_records=calc_records,
            conflict_records=conflict_records,
        )

        blocking_reasons: list[str] = []
        if agent_input.audit_output is not None and agent_input.audit_output.blocks_final_report:
            blocking_reasons.append(
                "Skeptical Evidence Auditor raised unresolved blocker objections."
            )
        if conflict_records:
            blocking_reasons.append(
                f"{len(conflict_records)} conflict record(s) require explicit resolution or human review."
            )
        if (
            agent_input.validation_report is None
            or agent_input.validation_report.status != ValidationStatus.PASSED
        ):
            blocking_reasons.append(
                "Deterministic EvidencePolicyValidator has not passed."
            )
        if not human_records and not agent_input.human_review_evidence_ids:
            blocking_reasons.append(
                "Authenticated human review evidence has not yet been recorded."
            )

        is_finalizable = len(blocking_reasons) == 0

        material_claims: list[ReportClaimEntry] = []
        for rec in (*obs_records, *calc_records, *doc_records):
            material_claims.append(
                ReportClaimEntry(
                    claim_id=uuid4(),
                    statement=rec.observation_or_exact_text,
                    claim_type=(
                        ClaimType.CALCULATION
                        if rec.evidence_type == EvidenceType.CALC
                        else ClaimType.DOCUMENT_FACT
                        if rec.evidence_type == EvidenceType.DOC
                        else ClaimType.OBSERVATION
                    ),
                    evidence_ids=(rec.evidence_id,),
                    evidence_types=(rec.evidence_type,),
                )
            )

        aoi = investigation.scope.area_of_interest
        analysis = agent_input.satellite_analysis
        alternatives = agent_input.alternatives
        jurisdiction = agent_input.jurisdiction
        rec_out = agent_input.records
        drafts_out = agent_input.public_record_drafts
        audit_out = agent_input.audit_output

        sections = ReportSections(
            executive_summary=(
                f"Investigation '{investigation.scope.title}' ({investigation_id}). "
                f"Cautious conclusion: {conclusion.value}. "
                f"Evidence summary: {len(obs_records)} OBS, {len(calc_records)} CALC, "
                f"{len(doc_records)} DOC, {len(hyp_records)} HYP, {len(missing_records)} MISSING, "
                f"{len(conflict_records)} CONFLICT, {len(human_records)} HUMAN records. "
                + (
                    "Finalization ready."
                    if is_finalizable
                    else f"Finalization blocked pending: {'; '.join(blocking_reasons)}"
                )
            ),
            investigation_location=(
                f"Geometry={aoi.geometry_type}, CRS={aoi.coordinate_reference_system}, "
                f"Coordinates={aoi.coordinates}."
            ),
            investigation_scope=investigation.scope.description,
            satellite_observations=(
                "; ".join(
                    f"[{r.evidence_id}] {r.observation_or_exact_text}" for r in obs_records
                )
                if obs_records
                else "No verified satellite observations retrieved."
            ),
            acquisition_dates=(
                f"{analysis.acquisition_dates[0].isoformat()} to {analysis.acquisition_dates[1].isoformat()}"
                if analysis is not None
                else "Acquisition dates unavailable."
            ),
            geospatial_methodology=(
                f"Method={analysis.method}, threshold={analysis.ndvi_change_threshold}, "
                f"CRS={analysis.raster.crs}, dimensions={analysis.raster.width}x{analysis.raster.height}, "
                f"data_designation={authoritative_provenance.status.value}, "
                f"cloud_mask_status={analysis.cloud_mask_status.value}."
                if analysis is not None
                else "Geospatial calculation did not run or failed."
            ),
            detected_changes=(
                f"[{calc_records[0].evidence_id if calc_records else 'N/A'}] "
                f"Potential spectral change: {analysis.potentially_changed_pixels} of "
                f"{analysis.valid_pixels} valid AOI pixels ({analysis.percent_valid_area_affected:.2f}%, "
                f"{analysis.potential_change_area_m2:.1f} m^2). Not confirmed deforestation."
                if analysis is not None
                else "No detected change metrics available."
            ),
            alternative_explanations=(
                "; ".join(
                    f"[{h.evidence_id}] {h.category.value} ({h.plausibility.value}): {h.explanation}"
                    for h in alternatives.hypotheses
                )
                if alternatives is not None and alternatives.hypotheses
                else "No alternative hypotheses generated."
            ),
            official_records_reviewed=(
                "; ".join(
                    f"[{d.evidence_id}] {d.title} ({d.authority}, boundary={d.boundary_comparison.value})"
                    for d in rec_out.documents
                )
                if rec_out is not None and rec_out.documents
                else "No official environmental permits/documents retrieved; missing records do not prove absence of approval."
            ),
            jurisdictional_findings=(
                f"{jurisdiction.country} / {jurisdiction.administrative_area} "
                f"[{jurisdiction.verification_basis.value}]. "
                + "; ".join(jurisdiction.uncertainty_notes)
                if jurisdiction is not None
                else "Jurisdiction undetermined."
            ),
            missing_records=(
                "; ".join(
                    f"[{r.evidence_id}] {r.observation_or_exact_text}" for r in missing_records
                )
                if missing_records
                else "None recorded."
            ),
            conflicting_evidence=(
                "; ".join(
                    f"[{r.evidence_id}] {r.observation_or_exact_text}" for r in conflict_records
                )
                if conflict_records
                else "None recorded."
            ),
            skeptical_audit_findings=(
                f"Outcome={audit_out.audit_outcome.value}, objections={len(audit_out.objections)}: "
                + "; ".join(
                    f"[{o.severity.value}] {o.reason}" for o in audit_out.objections
                )
                if audit_out is not None
                else "Skeptical audit not executed."
            ),
            evidence_limitations=(
                "; ".join(analysis.limitations)
                if analysis is not None
                else "Missing or incomplete satellite observations limit evidentiary confidence."
            ),
            confidence_assessment=(
                f"Data designation={authoritative_provenance.status.value} ({authoritative_provenance.reason}); "
                f"validation={agent_input.validation_report.status.value if agent_input.validation_report else 'PENDING'}; "
                f"human_review_count={len(human_records)}. "
                "No automatic illegality or deforestation conclusion is permitted."
            ),
            human_review_requirements=(
                "Authenticated human review is required to inspect evidence conflicts, "
                "validate public-records request drafts, and authorize any final conclusion."
                if not is_finalizable
                else "Authenticated human review and validation satisfied."
            ),
            recommended_next_actions=(
                "; ".join(
                    f"Review public-records draft {d.draft_id} for {d.target_authority} (action {d.proposed_action.action_id})."
                    for d in drafts_out.drafts
                )
                if drafts_out is not None and drafts_out.drafts
                else "Perform human verification of spectral change observations and official records."
            ),
        )

        report_id = uuid4()
        report_evidence_id = uuid4()
        now = datetime.now(timezone.utc)
        report = InvestigationReport(
            report_id=report_id,
            investigation_id=investigation_id,
            generated_at=now,
            cautious_conclusion=conclusion,
            sections=sections,
            material_claims=tuple(material_claims),
            evidence_by_type={k: tuple(v) for k, v in by_type.items()},
            unresolved_conflicts=tuple(r.evidence_id for r in conflict_records),
            is_finalizable=is_finalizable,
            blocking_reasons=tuple(blocking_reasons),
            report_evidence_id=report_evidence_id,
        )

        valid_links = tuple(r.evidence_id for r in records[:50])
        tool_record = context.ledger.append(
            EvidenceRecord(
                evidence_id=report_evidence_id,
                investigation_id=investigation_id,
                evidence_type=EvidenceType.TOOL,
                provenance=SourceProvenance(
                    source="EarthTrace Investigation Report and Action Planner",
                    source_file_reference=f"investigation-report:{report_id}",
                    retrieval_timestamp=now,
                ),
                observation_or_exact_text=(
                    f"Generated evidence-linked investigation report {report_id} "
                    f"with conclusion '{conclusion.value}' (finalizable={is_finalizable})."
                ),
                method_and_parameters={
                    "report_id": str(report_id),
                    "cautious_conclusion": conclusion.value,
                    "is_finalizable": is_finalizable,
                },
                structured_result=report.model_dump(mode="json"),
                verification_status=(
                    EvidenceVerificationStatus.VERIFIED
                    if is_finalizable
                    else EvidenceVerificationStatus.UNVERIFIED
                ),
                related_evidence_ids=valid_links,
                relationships=tuple(
                    EvidenceRelationship(
                        related_evidence_id=eid,
                        relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                    )
                    for eid in valid_links
                ),
            )
        )
        context.record_audit(
            investigation_id=investigation_id,
            actor=AgentResponsibility.INVESTIGATION_REPORT_AND_ACTION_PLANNER.value,
            actor_type=AuditActorType.AGENT,
            event_type=(
                AuditEventType.FINAL_REPORT_GENERATED
                if is_finalizable
                else AuditEventType.REPORT_GENERATED
            ),
            evidence_ids=(tool_record.evidence_id,),
            details={
                "report_id": str(report_id),
                "cautious_conclusion": conclusion.value,
                "is_finalizable": is_finalizable,
            },
        )
        finding = StructuredFinding(
            finding=(
                f"Report {report_id} generated with cautious conclusion '{conclusion.value}' "
                f"and {len(material_claims)} evidence-linked material claim(s)."
            ),
            evidence_ids=(tool_record.evidence_id,),
            uncertainty="; ".join(blocking_reasons) if blocking_reasons else None,
            structured_details={
                "cautious_conclusion": conclusion.value,
                "is_finalizable": is_finalizable,
            },
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            findings=(finding,),
            evidence_ids=(tool_record.evidence_id,),
            uncertainty=finding.uncertainty,
            execution=build_execution_metadata(started_at),
        )
        return ReportBuildOutput(
            investigation_id=investigation_id,
            report=report,
            envelope=envelope,
        )
    except Exception as exc:
        agent_error = error_from_exception(
            exc,
            component=AgentResponsibility.INVESTIGATION_REPORT_AND_ACTION_PLANNER.value,
        )
        raise RuntimeError(f"Report generation failed: {agent_error.message}") from exc


def _determine_cautious_conclusion(
    *,
    agent_input: ReportBuildInput,
    obs_records: list[EvidenceRecord],
    calc_records: list[EvidenceRecord],
    conflict_records: list[EvidenceRecord],
) -> CautiousConclusionCategory:
    analysis = agent_input.satellite_analysis
    if not obs_records or not calc_records or analysis is None:
        return CautiousConclusionCategory.INSUFFICIENT_EVIDENCE
    if analysis.valid_pixel_fraction < analysis.minimum_valid_pixel_fraction:
        return CautiousConclusionCategory.DETECTION_UNRELIABLE
    if agent_input.records is not None and agent_input.records.documents:
        relations = {doc.boundary_comparison for doc in agent_input.records.documents}
        if (
            BoundaryRelation.OUTSIDE_DOCUMENTED_BOUNDARY in relations
            or BoundaryRelation.PARTIALLY_OUTSIDE_DOCUMENTED_BOUNDARY in relations
        ):
            return CautiousConclusionCategory.CHANGE_OUTSIDE_DOCUMENTED_BOUNDARY_REFER_FOR_REVIEW
        if (
            relations == {BoundaryRelation.INSIDE_DOCUMENTED_BOUNDARY}
            and not conflict_records
            and analysis.potentially_changed_pixels >= 0
        ):
            return CautiousConclusionCategory.CONSISTENT_WITH_DOCUMENTED_APPROVAL
    if conflict_records or (
        agent_input.audit_output is not None
        and any(
            o.severity == AuditObjectionSeverity.BLOCKER
            for o in agent_input.audit_output.objections
        )
    ):
        return CautiousConclusionCategory.REQUIRES_FIELD_INVESTIGATION
    return CautiousConclusionCategory.NOT_EXPLAINED_BY_AVAILABLE_RECORDS
