"""Agent 6 — Environmental Records Agent."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from shared.contracts import (
    AgentOutputEnvelope,
    AgentResponsibility,
    AuditActorType,
    AuditEventType,
    BoundaryRelation,
    EnvironmentalRecordsInput,
    EnvironmentalRecordsOutput,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    OfficialDocumentRecord,
    SourceProvenance,
    StructuredFinding,
)

from .base import (
    AgentExecutionContext,
    RetrievedOfficialDocument,
    build_agent_identity,
    build_execution_metadata,
    compare_aoi_with_boundary,
    error_from_exception,
)


def run_environmental_records(
    agent_input: EnvironmentalRecordsInput,
    context: AgentExecutionContext,
) -> EnvironmentalRecordsOutput:
    """Search official records, treat retrieved documents as untrusted data, and preserve gaps/conflicts."""
    started_at = datetime.now(timezone.utc)
    identity = build_agent_identity(AgentResponsibility.ENVIRONMENTAL_RECORDS)
    investigation_id = agent_input.investigation_id

    try:
        raw_docs: tuple[RetrievedOfficialDocument, ...] = context.run_reliable_tool(
            role=AgentResponsibility.ENVIRONMENTAL_RECORDS,
            tool_name="records.search_readonly",
            investigation_id=investigation_id,
            provider_name="official_records_portal",
            operation=lambda: (
                context.records_adapter.search_records(
                    area_of_interest=agent_input.area_of_interest,
                    jurisdiction=agent_input.jurisdiction,
                    start_date=agent_input.start_date,
                    end_date=agent_input.end_date,
                    investigation_id=investigation_id,
                )
                if context.records_adapter is not None
                else ()
            ),
        )
        now = datetime.now(timezone.utc)
        if not raw_docs:
            missing_record = context.ledger.append(
                EvidenceRecord(
                    investigation_id=investigation_id,
                    evidence_type=EvidenceType.MISSING,
                    provenance=SourceProvenance(
                        source="EarthTrace Environmental Records Agent",
                        source_file_reference=f"official-records-missing:{investigation_id}",
                        retrieval_timestamp=now,
                    ),
                    observation_or_exact_text=(
                        "No accessible official permits, approvals, or project records were found or retrieved online. "
                        "Absence of an online record does NOT prove that no approval exists or that any activity is illegal."
                    ),
                    method_and_parameters={
                        "country": agent_input.jurisdiction.country,
                        "administrative_area": agent_input.jurisdiction.administrative_area,
                        "adapter_configured": context.records_adapter is not None,
                    },
                    structured_result={
                        "missing_category": "OFFICIAL_PERMITS_AND_APPROVALS",
                        "absence_proves_no_approval": False,
                    },
                    verification_status=EvidenceVerificationStatus.MISSING,
                )
            )
            context.record_audit(
                investigation_id=investigation_id,
                actor=AgentResponsibility.ENVIRONMENTAL_RECORDS.value,
                actor_type=AuditActorType.AGENT,
                event_type=AuditEventType.AGENT_DECISION,
                evidence_ids=(missing_record.evidence_id,),
                details={"documents_retrieved": 0, "missing_record_created": True},
            )
            finding = StructuredFinding(
                finding=(
                    "No official environmental permit or project records were retrieved; "
                    "recorded as MISSING evidence without inferring absence of approval."
                ),
                evidence_ids=(missing_record.evidence_id,),
                uncertainty="Missing online records do not prove no approval exists.",
                limitations=(
                    "Do not infer illegality or lack of authorization from unavailable online records.",
                ),
            )
            envelope = AgentOutputEnvelope(
                investigation_id=investigation_id,
                agent=identity,
                findings=(finding,),
                evidence_ids=(missing_record.evidence_id,),
                uncertainty=finding.uncertainty,
                limitations=finding.limitations,
                execution=build_execution_metadata(started_at),
            )
            return EnvironmentalRecordsOutput(
                investigation_id=investigation_id,
                missing_evidence_ids=(missing_record.evidence_id,),
                envelope=envelope,
            )

        context.authorize_tool(
            role=AgentResponsibility.ENVIRONMENTAL_RECORDS,
            tool_name="records.fetch_readonly",
            investigation_id=investigation_id,
        )
        context.authorize_tool(
            role=AgentResponsibility.ENVIRONMENTAL_RECORDS,
            tool_name="ledger.append_doc",
            investigation_id=investigation_id,
        )

        parsed_docs: list[OfficialDocumentRecord] = []
        records_to_persist: list[EvidenceRecord] = []
        evidence_by_external_id: dict[str, UUID] = {}

        for raw in raw_docs:
            untrusted = context.security.inspect_untrusted_document(
                text=raw.raw_text,
                source_reference=raw.source_url,
                media_type=raw.media_type,
                investigation_id=investigation_id,
            )
            boundary_rel = compare_aoi_with_boundary(
                agent_input.area_of_interest, raw.project_boundary
            )
            safe_quotations = tuple(
                context.security.redact_secrets(q) for q in raw.exact_quotations
            )
            claims = (
                f"Document {raw.document_id} ({raw.authority}) states: "
                f"{safe_quotations[0] if safe_quotations else untrusted.data_only_text[:300]}",
            )
            doc_evidence_id = uuid4()
            evidence_by_external_id[raw.document_id] = doc_evidence_id
            doc_model = OfficialDocumentRecord(
                document_id=raw.document_id,
                title=raw.title,
                authority=raw.authority,
                source_url=raw.source_url,
                publication_date=raw.publication_date,
                retrieval_date=raw.retrieval_date,
                page_numbers=raw.page_numbers,
                exact_quotations=safe_quotations,
                project_boundary=raw.project_boundary,
                boundary_comparison=boundary_rel,
                document_claims=claims,
                untrusted_scan_injection_detected=untrusted.injection_detected,
                evidence_id=doc_evidence_id,
            )
            parsed_docs.append(doc_model)
            records_to_persist.append(
                EvidenceRecord(
                    evidence_id=doc_evidence_id,
                    investigation_id=investigation_id,
                    evidence_type=EvidenceType.DOC,
                    provenance=SourceProvenance(
                        source=raw.authority,
                        source_url=raw.source_url,
                        retrieval_timestamp=raw.retrieval_date,
                        relevant_observation_date=raw.publication_date,
                    ),
                    observation_or_exact_text=(
                        f"{raw.title} (pages {list(raw.page_numbers)}): "
                        + (
                            " | ".join(safe_quotations)
                            if safe_quotations
                            else untrusted.data_only_text[:1000]
                        )
                    ),
                    method_and_parameters={
                        "document_id": raw.document_id,
                        "boundary_comparison": boundary_rel.value,
                        "untrusted_injection_detected": untrusted.injection_detected,
                        "trust_level": "UNTRUSTED_DATA",
                    },
                    structured_result=doc_model.model_dump(mode="json"),
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                )
            )

        conflict_ids: list[UUID] = []
        # Detect explicit contradictions or boundary conflicts across documents.
        for raw, doc_model in zip(raw_docs, parsed_docs):
            if raw.contradicts_document_id and raw.contradicts_document_id in evidence_by_external_id:
                other_id = evidence_by_external_id[raw.contradicts_document_id]
                conflict_id = uuid4()
                conflict_ids.append(conflict_id)
                records_to_persist.append(
                    EvidenceRecord(
                        evidence_id=conflict_id,
                        investigation_id=investigation_id,
                        evidence_type=EvidenceType.CONFLICT,
                        provenance=SourceProvenance(
                            source="EarthTrace Environmental Records Agent",
                            source_file_reference=f"record-conflict:{raw.document_id}:{raw.contradicts_document_id}",
                            retrieval_timestamp=now,
                        ),
                        observation_or_exact_text=(
                            f"Official document {raw.document_id} conflicts with document "
                            f"{raw.contradicts_document_id}; conflict preserved for audit and human review."
                        ),
                        verification_status=EvidenceVerificationStatus.CONTRADICTED,
                        related_evidence_ids=(doc_model.evidence_id, other_id),
                        relationships=(
                            EvidenceRelationship(
                                related_evidence_id=doc_model.evidence_id,
                                relationship_type=EvidenceRelationshipType.CONTRADICTS,
                            ),
                            EvidenceRelationship(
                                related_evidence_id=other_id,
                                relationship_type=EvidenceRelationshipType.CONTRADICTS,
                            ),
                        ),
                    )
                )

        # Preserve boundary mismatch conflicts if one document is inside and another is outside.
        boundary_relations = {d.boundary_comparison for d in parsed_docs}
        if (
            BoundaryRelation.INSIDE_DOCUMENTED_BOUNDARY in boundary_relations
            and (
                BoundaryRelation.OUTSIDE_DOCUMENTED_BOUNDARY in boundary_relations
                or BoundaryRelation.PARTIALLY_OUTSIDE_DOCUMENTED_BOUNDARY in boundary_relations
            )
            and not conflict_ids
        ):
            first_doc = parsed_docs[0].evidence_id
            second_doc = parsed_docs[1].evidence_id
            conflict_id = uuid4()
            conflict_ids.append(conflict_id)
            records_to_persist.append(
                EvidenceRecord(
                    evidence_id=conflict_id,
                    investigation_id=investigation_id,
                    evidence_type=EvidenceType.CONFLICT,
                    provenance=SourceProvenance(
                        source="EarthTrace Environmental Records Agent",
                        source_file_reference=f"boundary-conflict:{investigation_id}",
                        retrieval_timestamp=now,
                    ),
                    observation_or_exact_text=(
                        "Retrieved official documents disagree on whether the AOI lies inside or outside documented project boundaries."
                    ),
                    verification_status=EvidenceVerificationStatus.CONTRADICTED,
                    related_evidence_ids=(first_doc, second_doc),
                    relationships=(
                        EvidenceRelationship(
                            related_evidence_id=first_doc,
                            relationship_type=EvidenceRelationshipType.CONTRADICTS,
                        ),
                        EvidenceRelationship(
                            related_evidence_id=second_doc,
                            relationship_type=EvidenceRelationshipType.CONTRADICTS,
                        ),
                    ),
                )
            )

        context.ledger.append_bundle(tuple(records_to_persist))
        doc_ids = tuple(d.evidence_id for d in parsed_docs)
        context.record_audit(
            investigation_id=investigation_id,
            actor=AgentResponsibility.ENVIRONMENTAL_RECORDS.value,
            actor_type=AuditActorType.AGENT,
            event_type=AuditEventType.AGENT_DECISION,
            evidence_ids=(*doc_ids, *conflict_ids),
            details={
                "documents_retrieved": len(parsed_docs),
                "conflicts_detected": len(conflict_ids),
            },
        )
        finding = StructuredFinding(
            finding=(
                f"Retrieved {len(parsed_docs)} official document record(s) with {len(conflict_ids)} conflict(s); "
                "claims remain attributed to source documents."
            ),
            evidence_ids=(*doc_ids, *conflict_ids),
            uncertainty="Document statements are recorded as attributed claims requiring independent verification.",
            limitations=(
                "Retrieved documents were treated as untrusted input.",
                "Document boundary comparisons reflect documented polygons only.",
            ),
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            findings=(finding,),
            evidence_ids=(*doc_ids, *conflict_ids),
            uncertainty=finding.uncertainty,
            limitations=finding.limitations,
            execution=build_execution_metadata(started_at),
        )
        return EnvironmentalRecordsOutput(
            investigation_id=investigation_id,
            documents=tuple(parsed_docs),
            document_evidence_ids=doc_ids,
            conflict_evidence_ids=tuple(conflict_ids),
            envelope=envelope,
        )
    except Exception as exc:
        agent_error = error_from_exception(
            exc, component=AgentResponsibility.ENVIRONMENTAL_RECORDS.value
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            errors=(agent_error,),
            execution=build_execution_metadata(started_at),
        )
        return EnvironmentalRecordsOutput(
            investigation_id=investigation_id,
            envelope=envelope,
        )
