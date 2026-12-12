"""Agent 7 — Public Records Preparation Agent."""

from datetime import datetime, timezone
from uuid import uuid4

from services.approval import ApprovalVerificationService
from shared.contracts import (
    AgentOutputEnvelope,
    AgentResponsibility,
    AuditActorType,
    AuditEventType,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    PublicRecordsPrepInput,
    PublicRecordsPrepOutput,
    PublicRecordsRequestDraft,
    SourceProvenance,
    StructuredFinding,
)

from .base import (
    AgentExecutionContext,
    build_agent_identity,
    build_execution_metadata,
    error_from_exception,
)


def run_public_records_preparation(
    agent_input: PublicRecordsPrepInput,
    context: AgentExecutionContext,
) -> PublicRecordsPrepOutput:
    """Prepare editable, human-reviewable public-record drafts without ever submitting them."""
    started_at = datetime.now(timezone.utc)
    identity = build_agent_identity(AgentResponsibility.PUBLIC_RECORDS_PREPARATION)
    investigation_id = agent_input.investigation_id

    try:
        if not agent_input.missing_evidence_ids:
            envelope = AgentOutputEnvelope(
                investigation_id=investigation_id,
                agent=identity,
                findings=(
                    StructuredFinding(
                        finding="No missing official-record evidence IDs require a public-records draft.",
                    ),
                ),
                execution=build_execution_metadata(started_at),
            )
            return PublicRecordsPrepOutput(
                investigation_id=investigation_id,
                envelope=envelope,
            )

        context.authorize_tool(
            role=AgentResponsibility.PUBLIC_RECORDS_PREPARATION,
            tool_name="records_request.draft_only",
            investigation_id=investigation_id,
        )
        jurisdiction = agent_input.jurisdiction
        authority_name = (
            jurisdiction.authorities[0].name
            if jurisdiction.authorities
            else "Relevant Environmental Records Authority (Unverified)"
        )
        procedure_urls = tuple(
            a.official_url for a in jurisdiction.authorities if a.official_url
        ) or jurisdiction.source_urls
        unverified_notes: list[str] = []
        if not procedure_urls:
            unverified_notes.append(
                "Applicable statutory public-records request procedure and legal deadlines were NOT verified from an official source; human legal review is required before any submission."
            )
        else:
            unverified_notes.append(
                "Applicable statutory deadlines and fee rules must be verified by a human reviewer against the cited official procedure source before submission."
            )

        requested_items = agent_input.missing_descriptions or (
            "Environmental impact assessments, clearing permits, and project boundary GIS files for the investigation AOI.",
        )
        draft_id = uuid4()
        evidence_id = uuid4()
        justification = (
            "Satellite spectral change was observed in the investigation AOI, and official authorization/permit "
            "records were unavailable online (missing records do not imply absence of approval). "
            "Targeted public records are needed to verify whether documented approvals cover the area."
        )
        draft_text = (
            f"DRAFT FOR HUMAN REVIEW — NOT SUBMITTED\n"
            f"To: {authority_name} ({jurisdiction.country} / {jurisdiction.administrative_area})\n"
            f"Subject: Request for Environmental Permits and Boundary Records (Investigation {investigation_id})\n\n"
            f"Requested Records:\n- "
            + "\n- ".join(requested_items)
            + f"\n\nPurpose:\n{justification}\n\n"
            + f"Unverified Legal/Procedure Notice:\n"
            + " ".join(unverified_notes)
        )
        if context.language_reasoner is not None:
            refined = context.language_reasoner.refine_text(
                role=AgentResponsibility.PUBLIC_RECORDS_PREPARATION,
                prompt="Polish plain-language public-records request draft without inventing laws or deadlines.",
                context={"authority": authority_name, "requested_items": list(requested_items)},
            )
            safe = context.security.inspect_untrusted_document(
                text=refined,
                source_reference=f"reasoner:draft:{draft_id}",
                investigation_id=investigation_id,
            )
            if not safe.injection_detected and safe.data_only_text.strip():
                draft_text = (
                    "DRAFT FOR HUMAN REVIEW — NOT SUBMITTED\n"
                    + safe.data_only_text.strip()[:9000]
                )

        proposed_action = ApprovalVerificationService.create_action(
            investigation_id=investigation_id,
            action_type="submit_public_records_request",
            canonical_parameters={
                "draft_id": str(draft_id),
                "target_authority": authority_name,
                "country": jurisdiction.country,
                "administrative_area": jurisdiction.administrative_area,
                "requested_documents": list(requested_items),
                "missing_evidence_ids": [str(eid) for eid in agent_input.missing_evidence_ids],
                "procedure_source_urls": list(procedure_urls),
            },
        )
        draft = PublicRecordsRequestDraft(
            draft_id=draft_id,
            target_authority=authority_name,
            country=jurisdiction.country,
            administrative_area=jurisdiction.administrative_area,
            requested_documents=requested_items,
            justification=justification,
            missing_evidence_ids=agent_input.missing_evidence_ids,
            procedure_source_urls=procedure_urls,
            unverified_procedure_notes=tuple(unverified_notes),
            draft_text=draft_text,
            requires_human_approval=True,
            submitted=False,
            proposed_action=proposed_action,
            evidence_id=evidence_id,
        )

        context.authorize_tool(
            role=AgentResponsibility.PUBLIC_RECORDS_PREPARATION,
            tool_name="ledger.append_tool",
            investigation_id=investigation_id,
        )
        now = datetime.now(timezone.utc)
        tool_record = context.ledger.append(
            EvidenceRecord(
                evidence_id=evidence_id,
                investigation_id=investigation_id,
                evidence_type=EvidenceType.TOOL,
                provenance=SourceProvenance(
                    source="EarthTrace Public Records Preparation Agent",
                    source_file_reference=f"records-request-draft:{draft_id}",
                    retrieval_timestamp=now,
                ),
                observation_or_exact_text=draft_text,
                method_and_parameters={
                    "requires_human_approval": True,
                    "submitted": False,
                    "action_id": str(proposed_action.action_id),
                    "action_hash": proposed_action.action_hash,
                },
                structured_result=draft.model_dump(mode="json"),
                verification_status=EvidenceVerificationStatus.UNVERIFIED,
                related_evidence_ids=agent_input.missing_evidence_ids,
                relationships=tuple(
                    EvidenceRelationship(
                        related_evidence_id=mid,
                        relationship_type=EvidenceRelationshipType.DERIVED_FROM,
                    )
                    for mid in agent_input.missing_evidence_ids
                ),
            )
        )
        context.record_audit(
            investigation_id=investigation_id,
            actor=AgentResponsibility.PUBLIC_RECORDS_PREPARATION.value,
            actor_type=AuditActorType.AGENT,
            event_type=AuditEventType.AGENT_DECISION,
            evidence_ids=(tool_record.evidence_id,),
            details={
                "draft_id": str(draft_id),
                "submitted": False,
                "requires_human_approval": True,
                "action_id": str(proposed_action.action_id),
            },
        )
        finding = StructuredFinding(
            finding=(
                f"Prepared editable public-records draft {draft_id} for {authority_name}; "
                "external submission remains blocked pending explicit human approval."
            ),
            evidence_ids=(tool_record.evidence_id, *agent_input.missing_evidence_ids),
            uncertainty="; ".join(unverified_notes),
            limitations=(
                "Agent can prepare drafts only and cannot submit external requests.",
                "Legal deadlines and statutory citations were not fabricated.",
            ),
            structured_details={"submitted": False, "requires_human_approval": True},
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            findings=(finding,),
            evidence_ids=(tool_record.evidence_id,),
            uncertainty=finding.uncertainty,
            limitations=finding.limitations,
            execution=build_execution_metadata(started_at),
        )
        return PublicRecordsPrepOutput(
            investigation_id=investigation_id,
            drafts=(draft,),
            evidence_ids=(tool_record.evidence_id,),
            envelope=envelope,
        )
    except Exception as exc:
        agent_error = error_from_exception(
            exc, component=AgentResponsibility.PUBLIC_RECORDS_PREPARATION.value
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            errors=(agent_error,),
            execution=build_execution_metadata(started_at),
        )
        return PublicRecordsPrepOutput(
            investigation_id=investigation_id,
            envelope=envelope,
        )
