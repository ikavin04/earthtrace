"""Agent 8 — Independent Skeptical Evidence Auditor."""

from datetime import datetime, timezone
import math
import re
from uuid import UUID, uuid4

from shared.contracts import (
    AgentOutputEnvelope,
    AgentResponsibility,
    AuditActorType,
    AuditEventType,
    AuditObjection,
    AuditObjectionSeverity,
    ClaimType,
    DataDesignation,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    MaterialClaim,
    ObjectionResolutionStatus,
    SatelliteAnalysisResult,
    SkepticalAuditInput,
    SkepticalAuditOutput,
    SourceProvenance,
    StructuredFinding,
)

from .base import (
    AgentExecutionContext,
    build_agent_identity,
    build_execution_metadata,
    error_from_exception,
)


_ILLEGAL_LANGUAGE = re.compile(
    r"\b(illegal|unlawful|crime|criminal|guilty|violation\s+proven|confirmed\s+deforestation)\b",
    re.IGNORECASE,
)
_CAUSAL_CLAIM_LANGUAGE = re.compile(
    r"\b(proves?\s+(?:fire|deforestation|logging)|caused\s+by\s+(?:the\s+)?fire|definitely\s+caused)\b",
    re.IGNORECASE,
)
_OVERCONFIDENT_LANGUAGE = re.compile(
    r"\b(100%\s+certain|conclusively\s+proven|beyond\s+doubt|definitive\s+proof)\b",
    re.IGNORECASE,
)


def run_skeptical_evidence_auditor(
    agent_input: SkepticalAuditInput,
    context: AgentExecutionContext,
    *,
    max_correction_iterations: int = 2,
) -> SkepticalAuditOutput:
    """Challenge claims, math, imagery quality, and policy compliance using raw original records."""
    started_at = datetime.now(timezone.utc)
    identity = build_agent_identity(AgentResponsibility.SKEPTICAL_EVIDENCE_AUDITOR)
    investigation_id = agent_input.investigation_id

    try:
        context.authorize_tool(
            role=AgentResponsibility.SKEPTICAL_EVIDENCE_AUDITOR,
            tool_name="ledger.read_evidence",
            investigation_id=investigation_id,
        )
        # Verify original records are resolved from the ledger (rejecting summary-only illusions).
        ledger_records = context.ledger.list_for_investigation(investigation_id, limit=1000)
        ledger_by_id = {record.evidence_id: record for record in ledger_records}
        raw_by_id: dict[UUID, EvidenceRecord] = {}
        for record in agent_input.original_evidence_records:
            if record.investigation_id != investigation_id:
                continue
            persisted = ledger_by_id.get(record.evidence_id)
            raw_by_id[record.evidence_id] = persisted if persisted is not None else record

        objections: list[AuditObjection] = []

        # 1. Inspect raw records for source provenance, conflicts, and imagery quality.
        for record in raw_by_id.values():
            if not record.provenance.source_url and not record.provenance.source_file_reference:
                objections.append(
                    AuditObjection(
                        claim_being_challenged=f"Evidence record {record.evidence_id}",
                        relevant_evidence_ids=(record.evidence_id,),
                        reason="Original evidence lacks a source URL or stable file reference.",
                        severity=AuditObjectionSeverity.BLOCKER,
                        additional_evidence_required="Provide verifiable source URL or file reference.",
                        recommended_correction="Attach complete source provenance before citing this record.",
                        target_role=AgentResponsibility.SATELLITE_INTELLIGENCE,
                        resolution_status=ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE,
                    )
                )
            if record.evidence_type == EvidenceType.CONFLICT or (
                record.verification_status == EvidenceVerificationStatus.CONTRADICTED
            ):
                objections.append(
                    AuditObjection(
                        claim_being_challenged=record.observation_or_exact_text,
                        relevant_evidence_ids=(record.evidence_id, *record.related_evidence_ids),
                        reason="Unresolved contradiction exists across official or observational records.",
                        severity=AuditObjectionSeverity.BLOCKER,
                        additional_evidence_required="Human review or authoritative reconciliation of conflicting sources.",
                        recommended_correction="Preserve conflict and escalate to human review.",
                        target_role=AgentResponsibility.ENVIRONMENTAL_RECORDS,
                        resolution_status=ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW,
                    )
                )
            if record.evidence_type == EvidenceType.CALC:
                _audit_calculation_record(record, agent_input.satellite_analysis, objections)

        # 2. Independently inspect SatelliteAnalysisResult if present.
        if agent_input.satellite_analysis is not None:
            _audit_satellite_analysis(
                agent_input.satellite_analysis,
                raw_by_id,
                objections,
            )

        # 3. Challenge each proposed claim against raw underlying records (never agent agreement).
        for claim in agent_input.claims:
            _audit_claim(claim, raw_by_id, agent_input.satellite_analysis, objections)

        # 4. Route or escalate based on bounded correction budget.
        final_objections: list[AuditObjection] = []
        escalated_any = False
        for obj in objections:
            if (
                obj.resolution_status == ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE
                and agent_input.correction_iteration >= max_correction_iterations
            ):
                escalated_any = True
                final_objections.append(
                    obj.model_copy(
                        update={
                            "resolution_status": ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW,
                        }
                    )
                )
            else:
                if obj.resolution_status == ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW:
                    escalated_any = True
                final_objections.append(obj)

        blocks_final = any(
            obj.severity == AuditObjectionSeverity.BLOCKER for obj in final_objections
        )
        has_correctable_blocker = any(
            obj.severity == AuditObjectionSeverity.BLOCKER
            and obj.resolution_status == ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE
            for obj in final_objections
        )
        has_correctable_any = any(
            obj.resolution_status == ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE
            for obj in final_objections
        )
        if not final_objections:
            audit_outcome = ObjectionResolutionStatus.ACCEPTED
        elif has_correctable_blocker and agent_input.correction_iteration < max_correction_iterations:
            audit_outcome = ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE
        elif escalated_any or agent_input.correction_iteration >= max_correction_iterations:
            audit_outcome = ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW
        elif has_correctable_any:
            audit_outcome = ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE
        else:
            audit_outcome = ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW

        routed_roles = tuple(
            dict.fromkeys(
                obj.target_role
                for obj in final_objections
                if obj.resolution_status == ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE
            )
        )

        created_evidence_ids: list[UUID] = []
        if final_objections:
            context.authorize_tool(
                role=AgentResponsibility.SKEPTICAL_EVIDENCE_AUDITOR,
                tool_name="auditor.create_objection",
                investigation_id=investigation_id,
            )
            context.authorize_tool(
                role=AgentResponsibility.SKEPTICAL_EVIDENCE_AUDITOR,
                tool_name="ledger.append_conflict",
                investigation_id=investigation_id,
            )
            now = datetime.now(timezone.utc)
            to_append: list[EvidenceRecord] = []
            for obj in final_objections:
                valid_related = tuple(
                    eid for eid in dict.fromkeys(obj.relevant_evidence_ids) if eid in ledger_by_id
                )
                to_append.append(
                    EvidenceRecord(
                        evidence_id=uuid4(),
                        investigation_id=investigation_id,
                        evidence_type=(
                            EvidenceType.CONFLICT
                            if obj.severity == AuditObjectionSeverity.BLOCKER
                            else EvidenceType.TOOL
                        ),
                        provenance=SourceProvenance(
                            source="EarthTrace Skeptical Evidence Auditor",
                            source_file_reference=f"audit-objection:{obj.objection_id}",
                            retrieval_timestamp=now,
                        ),
                        observation_or_exact_text=(
                            f"Audit objection [{obj.severity.value}]: {obj.reason} "
                            f"(Challenged: {obj.claim_being_challenged[:200]})"
                        ),
                        method_and_parameters={
                            "objection_id": str(obj.objection_id),
                            "severity": obj.severity.value,
                            "resolution_status": obj.resolution_status.value,
                            "target_role": obj.target_role.value,
                        },
                        structured_result=obj.model_dump(mode="json"),
                        verification_status=(
                            EvidenceVerificationStatus.CONTRADICTED
                            if obj.severity == AuditObjectionSeverity.BLOCKER
                            else EvidenceVerificationStatus.VERIFIED
                        ),
                        related_evidence_ids=valid_related,
                        relationships=tuple(
                            EvidenceRelationship(
                                related_evidence_id=eid,
                                relationship_type=EvidenceRelationshipType.CONTRADICTS
                                if obj.severity == AuditObjectionSeverity.BLOCKER
                                else EvidenceRelationshipType.RELATED,
                            )
                            for eid in valid_related
                        ),
                    )
                )
            persisted = context.ledger.append_bundle(tuple(to_append))
            created_evidence_ids.extend(r.evidence_id for r in persisted)
            context.record_audit(
                investigation_id=investigation_id,
                actor=AgentResponsibility.SKEPTICAL_EVIDENCE_AUDITOR.value,
                actor_type=AuditActorType.AGENT,
                event_type=AuditEventType.AUDIT_OBJECTION,
                evidence_ids=tuple(created_evidence_ids),
                details={
                    "objection_count": len(final_objections),
                    "blocks_final_report": blocks_final,
                    "audit_outcome": audit_outcome.value,
                },
            )

        finding = StructuredFinding(
            finding=(
                f"Skeptical audit completed with {len(final_objections)} objection(s); "
                f"outcome={audit_outcome.value}, blocks_final_report={blocks_final}."
            ),
            evidence_ids=tuple(created_evidence_ids) or tuple(raw_by_id)[:5],
            uncertainty=(
                "Audit objections preserve unresolved evidentiary gaps rather than collapsing them."
            ),
            structured_details={
                "objection_count": len(final_objections),
                "blocks_final_report": blocks_final,
                "audit_outcome": audit_outcome.value,
            },
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            findings=(finding,),
            evidence_ids=tuple(created_evidence_ids),
            uncertainty=finding.uncertainty,
            execution=build_execution_metadata(started_at),
        )
        return SkepticalAuditOutput(
            investigation_id=investigation_id,
            objections=tuple(final_objections),
            audit_outcome=audit_outcome,
            blocks_final_report=blocks_final,
            routed_correction_roles=routed_roles,
            evidence_ids=tuple(created_evidence_ids),
            envelope=envelope,
        )
    except Exception as exc:
        agent_error = error_from_exception(
            exc, component=AgentResponsibility.SKEPTICAL_EVIDENCE_AUDITOR.value
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            errors=(agent_error,),
            execution=build_execution_metadata(started_at),
        )
        return SkepticalAuditOutput(
            investigation_id=investigation_id,
            audit_outcome=ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW,
            blocks_final_report=True,
            envelope=envelope,
        )


def _audit_calculation_record(
    record: EvidenceRecord,
    analysis: SatelliteAnalysisResult | None,
    objections: list[AuditObjection],
) -> None:
    sr = record.structured_result
    valid_px = sr.get("valid_pixels")
    changed_px = sr.get("potentially_changed_pixels")
    area_m2 = sr.get("potential_change_area_m2")
    pct = sr.get("percent_valid_area_affected")
    params = record.method_and_parameters.get("processing_parameters")
    pixel_area = params.get("pixel_area_m2") if isinstance(params, dict) else None
    if pixel_area is None and isinstance(sr.get("processing_parameters"), dict):
        pixel_area = sr["processing_parameters"].get("pixel_area_m2")
    if (
        isinstance(valid_px, (int, float))
        and isinstance(changed_px, (int, float))
        and isinstance(area_m2, (int, float))
        and isinstance(pixel_area, (int, float))
        and valid_px > 0
    ):
        expected_area = float(changed_px) * float(pixel_area)
        if not math.isclose(float(area_m2), expected_area, rel_tol=1e-6, abs_tol=1e-6):
            objections.append(
                AuditObjection(
                    claim_being_challenged=f"Calculation area in {record.evidence_id}",
                    relevant_evidence_ids=(record.evidence_id,),
                    reason=(
                        f"Reported area {area_m2} m^2 does not match changed_pixels ({changed_px}) * "
                        f"pixel_area_m2 ({pixel_area}) = {expected_area} m^2."
                    ),
                    severity=AuditObjectionSeverity.BLOCKER,
                    additional_evidence_required="Recalculated deterministic raster area output.",
                    recommended_correction="Re-run deterministic Change Detection calculation.",
                    target_role=AgentResponsibility.CHANGE_DETECTION,
                    resolution_status=ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE,
                )
            )
    if (
        isinstance(valid_px, (int, float))
        and isinstance(changed_px, (int, float))
        and isinstance(pct, (int, float))
        and valid_px > 0
    ):
        expected_pct = float(changed_px) / float(valid_px) * 100.0
        if not math.isclose(float(pct), expected_pct, rel_tol=1e-6, abs_tol=1e-6):
            objections.append(
                AuditObjection(
                    claim_being_challenged=f"Affected percentage in {record.evidence_id}",
                    relevant_evidence_ids=(record.evidence_id,),
                    reason=(
                        f"Reported percentage {pct}% does not match {changed_px}/{valid_px}*100 = {expected_pct:.4f}%."
                    ),
                    severity=AuditObjectionSeverity.BLOCKER,
                    additional_evidence_required="Consistent pixel count and percentage calculation.",
                    recommended_correction="Re-run deterministic Change Detection calculation.",
                    target_role=AgentResponsibility.CHANGE_DETECTION,
                    resolution_status=ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE,
                )
            )
    if sr.get("cloud_mask_status") == "UNAVAILABLE":
        objections.append(
            AuditObjection(
                claim_being_challenged=f"Cloud masking for calculation {record.evidence_id}",
                relevant_evidence_ids=(record.evidence_id,),
                reason="Cloud mask (SCL) was unavailable; cloud/shadow contamination may cause false NDVI differences.",
                severity=AuditObjectionSeverity.WARNING,
                additional_evidence_required="Paired SCL cloud-masked observations or human visual review.",
                recommended_correction="Prefer paired SCL observations or retain detection uncertainty.",
                target_role=AgentResponsibility.SATELLITE_INTELLIGENCE,
                resolution_status=ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW,
            )
        )


def _audit_satellite_analysis(
    analysis: SatelliteAnalysisResult,
    raw_by_id: dict[UUID, EvidenceRecord],
    objections: list[AuditObjection],
) -> None:
    if analysis.data_designation == DataDesignation.SYNTHETIC:
        objections.append(
            AuditObjection(
                claim_being_challenged="Satellite change calculation uses SYNTHETIC raster inputs.",
                relevant_evidence_ids=tuple(
                    eid for eid, rec in raw_by_id.items() if rec.evidence_type == EvidenceType.CALC
                ),
                reason="Synthetic data validates deterministic processing mechanics only and is not real-world observation evidence.",
                severity=AuditObjectionSeverity.WARNING,
                additional_evidence_required="Real Sentinel-2 observations for operational environmental conclusions.",
                recommended_correction="Keep synthetic designation explicit in final report.",
                target_role=AgentResponsibility.SATELLITE_INTELLIGENCE,
                resolution_status=ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW,
            )
        )
    if analysis.valid_pixel_fraction < 0.7:
        objections.append(
            AuditObjection(
                claim_being_challenged="AOI valid-pixel coverage quality",
                relevant_evidence_ids=tuple(
                    eid for eid, rec in raw_by_id.items() if rec.evidence_type == EvidenceType.CALC
                ),
                reason=(
                    f"Only {analysis.valid_pixel_fraction:.1%} of AOI pixels were valid after cloud/NoData masking; "
                    "imagery quality is partially degraded."
                ),
                severity=AuditObjectionSeverity.WARNING,
                additional_evidence_required="Clearer acquisition dates or field corroboration.",
                recommended_correction="Report partial AOI cloud contamination prominently.",
                target_role=AgentResponsibility.SATELLITE_INTELLIGENCE,
                resolution_status=ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW,
            )
        )


def _audit_claim(
    claim: MaterialClaim,
    raw_by_id: dict[UUID, EvidenceRecord],
    analysis: SatelliteAnalysisResult | None,
    objections: list[AuditObjection],
) -> None:
    cited = [raw_by_id[eid] for eid in claim.evidence_ids if eid in raw_by_id]
    missing_refs = [eid for eid in claim.evidence_ids if eid not in raw_by_id]

    if claim.material and (not claim.evidence_ids or missing_refs):
        objections.append(
            AuditObjection(
                claim_being_challenged=claim.statement,
                challenged_claim_id=claim.claim_id,
                relevant_evidence_ids=claim.evidence_ids,
                reason="Material claim lacks resolvable original evidence records in the Evidence Ledger.",
                severity=AuditObjectionSeverity.BLOCKER,
                additional_evidence_required="Original persisted evidence IDs supporting the claim.",
                recommended_correction="Remove unsupported claim or supply original evidence.",
                target_role=AgentResponsibility.INVESTIGATION_REPORT_AND_ACTION_PLANNER,
                resolution_status=ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE,
            )
        )

    if claim.claim_type == ClaimType.NO_APPROVAL_EXISTS or (
        any(rec.evidence_type == EvidenceType.MISSING for rec in cited)
        and claim.claim_type != ClaimType.MISSING_RECORD
    ):
        objections.append(
            AuditObjection(
                claim_being_challenged=claim.statement,
                challenged_claim_id=claim.claim_id,
                relevant_evidence_ids=claim.evidence_ids,
                reason="Missing or unavailable online records cannot prove absence of approval or support factual claims.",
                severity=AuditObjectionSeverity.BLOCKER,
                additional_evidence_required="Authoritative public-record response confirming permit status.",
                recommended_correction="Reclassify gap as MISSING_RECORD and prepare human-reviewed records request.",
                target_role=AgentResponsibility.ENVIRONMENTAL_RECORDS,
                resolution_status=ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE,
            )
        )

    if claim.claim_type == ClaimType.FIRE_CAUSATION or _CAUSAL_CLAIM_LANGUAGE.search(claim.statement):
        objections.append(
            AuditObjection(
                claim_being_challenged=claim.statement,
                challenged_claim_id=claim.claim_id,
                relevant_evidence_ids=claim.evidence_ids,
                reason="Temporal or spatial proximity to fire/disturbance does not prove causation.",
                severity=AuditObjectionSeverity.BLOCKER,
                additional_evidence_required="Independent field or forensic causal evidence.",
                recommended_correction="Keep fire as an unverified competing hypothesis (HYP).",
                target_role=AgentResponsibility.ENVIRONMENTAL_ALTERNATIVE_EXPLANATION,
                resolution_status=ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE,
            )
        )

    if claim.claim_type == ClaimType.LEGAL_CONCLUSION or _ILLEGAL_LANGUAGE.search(claim.statement):
        objections.append(
            AuditObjection(
                claim_being_challenged=claim.statement,
                challenged_claim_id=claim.claim_id,
                relevant_evidence_ids=claim.evidence_ids,
                reason="Unsupported legal or confirmed-deforestation assertion exceeds deterministic and documentary evidence.",
                severity=AuditObjectionSeverity.BLOCKER,
                additional_evidence_required="Verified official records and authenticated human legal/domain review.",
                recommended_correction="Replace with cautious observation language and refer for human review.",
                target_role=AgentResponsibility.INVESTIGATION_REPORT_AND_ACTION_PLANNER,
                resolution_status=ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW,
            )
        )

    if claim.claim_type == ClaimType.DEFORESTATION_CONFIRMATION and not any(
        rec.evidence_type == EvidenceType.HUMAN
        and rec.verification_status == EvidenceVerificationStatus.VERIFIED
        for rec in cited
    ):
        objections.append(
            AuditObjection(
                claim_being_challenged=claim.statement,
                challenged_claim_id=claim.claim_id,
                relevant_evidence_ids=claim.evidence_ids,
                reason="NDVI spectral change cannot confirm deforestation without independent verified human review.",
                severity=AuditObjectionSeverity.BLOCKER,
                additional_evidence_required="Authenticated human review and corroborating ground evidence.",
                recommended_correction="Report as potential spectral change pending human verification.",
                target_role=AgentResponsibility.CHANGE_DETECTION,
                resolution_status=ObjectionResolutionStatus.ESCALATED_TO_HUMAN_REVIEW,
            )
        )

    if _OVERCONFIDENT_LANGUAGE.search(claim.statement) and any(
        rec.verification_status != EvidenceVerificationStatus.VERIFIED for rec in cited
    ):
        objections.append(
            AuditObjection(
                claim_being_challenged=claim.statement,
                challenged_claim_id=claim.claim_id,
                relevant_evidence_ids=claim.evidence_ids,
                reason="Claim states high certainty despite unverified, synthetic, or incomplete underlying records.",
                severity=AuditObjectionSeverity.BLOCKER,
                additional_evidence_required="Calibrated uncertainty statement matching verification status.",
                recommended_correction="Lower confidence statement to reflect unverified evidence.",
                target_role=AgentResponsibility.INVESTIGATION_REPORT_AND_ACTION_PLANNER,
                resolution_status=ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE,
            )
        )

    # Check numerical consistency of claimed metric_values against CALC records.
    calc_records = [rec for rec in cited if rec.evidence_type == EvidenceType.CALC]
    if claim.metric_values and calc_records:
        for metric, expected in claim.metric_values.items():
            matched = any(
                metric in rec.structured_result and rec.structured_result[metric] == expected
                for rec in calc_records
            )
            if not matched:
                objections.append(
                    AuditObjection(
                        claim_being_challenged=claim.statement,
                        challenged_claim_id=claim.claim_id,
                        relevant_evidence_ids=claim.evidence_ids,
                        reason=f"Claimed metric '{metric}={expected}' disagrees with original CALC ledger record.",
                        severity=AuditObjectionSeverity.BLOCKER,
                        additional_evidence_required="Accurate metric value matching persisted CALC evidence.",
                        recommended_correction="Align claimed metrics with deterministic CALC output.",
                        target_role=AgentResponsibility.CHANGE_DETECTION,
                        resolution_status=ObjectionResolutionStatus.NEEDS_ADDITIONAL_EVIDENCE,
                    )
                )
