"""Agent 4 — Environmental Alternative Explanation Agent."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from shared.contracts import (
    AgentOutputEnvelope,
    AgentResponsibility,
    AlternativeCategory,
    AlternativeExplanationInput,
    AlternativeExplanationOutput,
    AlternativeHypothesis,
    AuditActorType,
    AuditEventType,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    HypothesisPlausibility,
    SourceProvenance,
    StructuredFinding,
)

from .base import (
    AgentExecutionContext,
    build_agent_identity,
    build_execution_metadata,
    error_from_exception,
)


_DEFAULT_CANDIDATE_CATEGORIES: tuple[tuple[AlternativeCategory, str, str, str], ...] = (
    (
        AlternativeCategory.SEASONAL_VARIATION,
        "Seasonal phenology and moisture variation",
        "Vegetation greenness (NDVI) fluctuates naturally between wet/dry seasons, leaf-off cycles, and non-anniversary acquisition dates.",
        "Phenological shifts alone do not confirm whether canopy returned in subsequent seasons without multi-year series.",
    ),
    (
        AlternativeCategory.AGRICULTURE,
        "Agricultural crop planting or harvest cycle",
        "Cropland tilling, harvest, and fallow rotations produce sharp NDVI decreases between two optical dates.",
        "Requires land-use parcel context or multi-date persistence beyond a two-date optical pair.",
    ),
    (
        AlternativeCategory.PLANTATION_HARVESTING,
        "Managed timber or commercial plantation rotation",
        "Planned plantation felling and replanting cycles exhibit rapid spectral change indistinguishable from clearing in a single NDVI difference.",
        "Requires official forestry/plantation management records to separate rotational harvest from unpermitted clearing.",
    ),
    (
        AlternativeCategory.FIRE,
        "Wildfire or controlled burn disturbance",
        "Fire can reduce live green vegetation and lower NDVI temporarily or permanently.",
        "Temporal or spatial proximity to a fire detection does not prove fire caused the observed spectral change.",
    ),
)


def run_environmental_alternatives(
    agent_input: AlternativeExplanationInput,
    context: AgentExecutionContext,
) -> AlternativeExplanationOutput:
    """Generate competing environmental hypotheses strictly as unverified HYP records."""
    started_at = datetime.now(timezone.utc)
    identity = build_agent_identity(
        AgentResponsibility.ENVIRONMENTAL_ALTERNATIVE_EXPLANATION
    )
    investigation_id = agent_input.investigation_id

    try:
        context.authorize_tool(
            role=AgentResponsibility.ENVIRONMENTAL_ALTERNATIVE_EXPLANATION,
            tool_name="hypotheses.generate",
            investigation_id=investigation_id,
        )
        now = datetime.now(timezone.utc)
        analysis = agent_input.analysis
        signals_by_category: dict[AlternativeCategory, list] = {}
        for signal in agent_input.context_signals:
            signals_by_category.setdefault(signal.signal_type, []).append(signal)

        temporal_relation = "No satellite acquisition pair available for temporal evaluation."
        if analysis is not None:
            early_dt, late_dt = analysis.acquisition_dates
            gap_days = (late_dt - early_dt).days
            temporal_relation = (
                f"Observed between {early_dt.date().isoformat()} and {late_dt.date().isoformat()} "
                f"({gap_days} days apart)."
            )

        base_evidence = tuple(
            dict.fromkeys(
                (
                    *(
                        (agent_input.calculation_evidence_id,)
                        if agent_input.calculation_evidence_id is not None
                        else ()
                    ),
                    *agent_input.observation_evidence_ids,
                )
            )
        )

        hypotheses_to_persist: list[tuple[AlternativeHypothesis, EvidenceRecord]] = []
        missing_records: list[EvidenceRecord] = []

        if not agent_input.context_signals:
            missing_context = EvidenceRecord(
                investigation_id=investigation_id,
                evidence_type=EvidenceType.MISSING,
                provenance=SourceProvenance(
                    source="EarthTrace Alternative Explanation Agent",
                    source_file_reference=f"alternative-context-missing:{investigation_id}",
                    retrieval_timestamp=now,
                ),
                observation_or_exact_text=(
                    "No independent fire, meteorological, land-use, or agricultural context observations "
                    "were supplied; alternative explanations remain unverified competing hypotheses."
                ),
                verification_status=EvidenceVerificationStatus.MISSING,
            )
            missing_records.append(missing_context)

        # Build competing hypotheses from supplied signals + core competing categories.
        seen_categories: set[AlternativeCategory] = set()
        for category, signals in signals_by_category.items():
            seen_categories.add(category)
            signal_evidence_ids = tuple(
                s.evidence_id for s in signals if s.evidence_id is not None
            )
            supporting = tuple(dict.fromkeys((*base_evidence, *signal_evidence_ids)))
            summary_text = "; ".join(s.summary for s in signals)
            if category == AlternativeCategory.FIRE:
                plausibility = HypothesisPlausibility.MODERATE
                weakness = (
                    "Nearby or roughly concurrent fire activity is correlational only and does NOT establish causation."
                )
            else:
                plausibility = HypothesisPlausibility.MODERATE
                weakness = (
                    "Signal supports plausibility as a competing explanation, not conclusive proof."
                )
            explanation = (
                f"Competing hypothesis ({category.value}): {summary_text}. "
                "Remains a hypothesis rather than a verified causal finding."
            )
            if context.language_reasoner is not None:
                refined = context.language_reasoner.refine_text(
                    role=AgentResponsibility.ENVIRONMENTAL_ALTERNATIVE_EXPLANATION,
                    prompt="Explain competing environmental hypothesis cautiously without claiming causation.",
                    context={"category": category.value, "summary": summary_text},
                )
                safe = context.security.inspect_untrusted_document(
                    text=refined,
                    source_reference=f"reasoner:hyp:{category.value}",
                    investigation_id=investigation_id,
                )
                if not safe.injection_detected and safe.data_only_text.strip():
                    explanation = safe.data_only_text.strip()[:3500]

            hyp_id = uuid4()
            hyp_evidence_id = uuid4()
            hyp_obj = AlternativeHypothesis(
                hypothesis_id=hyp_id,
                category=category,
                title=f"Alternative explanation: {category.value.replace('_', ' ').title()}",
                explanation=explanation,
                plausibility=plausibility,
                plausibility_rationale=f"Derived from {len(signals)} contextual signal(s) within investigation window.",
                weakness_rationale=weakness,
                temporal_relationship=temporal_relation,
                supporting_evidence_ids=supporting,
                contradicting_evidence_ids=(),
                missing_observations=(
                    ("Independent field verification or multi-year optical/SAR series missing.",)
                    if not signal_evidence_ids
                    else ()
                ),
                evidence_id=hyp_evidence_id,
            )
            hypotheses_to_persist.append(
                (
                    hyp_obj,
                    _hypothesis_evidence_record(
                        investigation_id=investigation_id,
                        hypothesis=hyp_obj,
                        now=now,
                        source=signals[0].source,
                        source_url=signals[0].source_url,
                        related_ids=supporting,
                    ),
                )
            )

        for category, title, explanation, weakness in _DEFAULT_CANDIDATE_CATEGORIES:
            if category in seen_categories:
                continue
            seen_categories.add(category)
            hyp_id = uuid4()
            hyp_evidence_id = uuid4()
            hyp_obj = AlternativeHypothesis(
                hypothesis_id=hyp_id,
                category=category,
                title=title,
                explanation=explanation,
                plausibility=HypothesisPlausibility.UNCERTAIN,
                plausibility_rationale=(
                    "Plausible non-deforestation process that can produce similar two-date NDVI decreases."
                ),
                weakness_rationale=weakness,
                temporal_relationship=temporal_relation,
                supporting_evidence_ids=base_evidence,
                contradicting_evidence_ids=(),
                missing_observations=(
                    f"No independent dataset verified or ruled out {category.value.lower()}.",
                ),
                evidence_id=hyp_evidence_id,
            )
            hypotheses_to_persist.append(
                (
                    hyp_obj,
                    _hypothesis_evidence_record(
                        investigation_id=investigation_id,
                        hypothesis=hyp_obj,
                        now=now,
                        source="EarthTrace Alternative Explanation Agent",
                        source_url=None,
                        related_ids=base_evidence,
                    ),
                )
            )

        context.authorize_tool(
            role=AgentResponsibility.ENVIRONMENTAL_ALTERNATIVE_EXPLANATION,
            tool_name="ledger.append_hyp",
            investigation_id=investigation_id,
        )
        all_records = tuple([*missing_records, *(rec for _, rec in hypotheses_to_persist)])
        context.ledger.append_bundle(all_records)
        hypotheses = tuple(h for h, _ in hypotheses_to_persist)
        hyp_ids = tuple(h.evidence_id for h in hypotheses)
        missing_ids = tuple(r.evidence_id for r in missing_records)

        context.record_audit(
            investigation_id=investigation_id,
            actor=AgentResponsibility.ENVIRONMENTAL_ALTERNATIVE_EXPLANATION.value,
            actor_type=AuditActorType.AGENT,
            event_type=AuditEventType.AGENT_DECISION,
            evidence_ids=(*hyp_ids, *missing_ids),
            details={
                "hypothesis_count": len(hypotheses),
                "categories": [h.category.value for h in hypotheses],
            },
        )
        finding = StructuredFinding(
            finding=(
                f"Generated {len(hypotheses)} competing environmental hypotheses as unverified HYP records; "
                "multiple explanations remain preserved."
            ),
            evidence_ids=(*hyp_ids, *missing_ids),
            uncertainty="Hypotheses cannot be promoted to verified facts without independent evidence.",
            limitations=(
                "Alternative explanations are hypotheses, not verified causes.",
                "Spatial/temporal proximity to fire or disturbance does not establish causation.",
            ),
            structured_details={"hypothesis_count": len(hypotheses)},
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            findings=(finding,),
            evidence_ids=(*hyp_ids, *missing_ids),
            uncertainty=finding.uncertainty,
            limitations=finding.limitations,
            execution=build_execution_metadata(started_at),
        )
        return AlternativeExplanationOutput(
            investigation_id=investigation_id,
            hypotheses=hypotheses,
            hypothesis_evidence_ids=hyp_ids,
            missing_evidence_ids=missing_ids,
            envelope=envelope,
        )
    except Exception as exc:
        agent_error = error_from_exception(
            exc,
            component=AgentResponsibility.ENVIRONMENTAL_ALTERNATIVE_EXPLANATION.value,
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            errors=(agent_error,),
            execution=build_execution_metadata(started_at),
        )
        return AlternativeExplanationOutput(
            investigation_id=investigation_id,
            envelope=envelope,
        )


def _hypothesis_evidence_record(
    *,
    investigation_id: UUID,
    hypothesis: AlternativeHypothesis,
    now: datetime,
    source: str,
    source_url: str | None,
    related_ids: tuple[UUID, ...],
) -> EvidenceRecord:
    return EvidenceRecord(
        evidence_id=hypothesis.evidence_id,
        investigation_id=investigation_id,
        evidence_type=EvidenceType.HYP,
        provenance=SourceProvenance(
            source=source,
            source_url=source_url,
            source_file_reference=None if source_url else f"hypothesis:{hypothesis.hypothesis_id}",
            retrieval_timestamp=now,
        ),
        observation_or_exact_text=f"{hypothesis.title}: {hypothesis.explanation}",
        method_and_parameters={
            "category": hypothesis.category.value,
            "plausibility": hypothesis.plausibility.value,
            "temporal_relationship": hypothesis.temporal_relationship,
        },
        structured_result=hypothesis.model_dump(mode="json"),
        verification_status=EvidenceVerificationStatus.UNVERIFIED,
        related_evidence_ids=related_ids,
        relationships=tuple(
            EvidenceRelationship(
                related_evidence_id=rid,
                relationship_type=EvidenceRelationshipType.RELATED,
            )
            for rid in related_ids
        ),
    )
