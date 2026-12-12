"""Agent 5 — Jurisdiction Intelligence Agent."""

from datetime import datetime, timezone

from shared.contracts import (
    AgentOutputEnvelope,
    AgentResponsibility,
    AuditActorType,
    AuditEventType,
    AuthorityCandidate,
    EvidenceRecord,
    EvidenceType,
    EvidenceVerificationStatus,
    JurisdictionInput,
    JurisdictionOutput,
    JurisdictionProfile,
    JurisdictionVerificationBasis,
    SourceProvenance,
    StructuredFinding,
)

from .base import (
    AgentExecutionContext,
    build_agent_identity,
    build_execution_metadata,
    error_from_exception,
)


def run_jurisdiction_intelligence(
    agent_input: JurisdictionInput,
    context: AgentExecutionContext,
) -> JurisdictionOutput:
    """Identify jurisdiction from official adapter or emit explicit uncertain/missing records."""
    started_at = datetime.now(timezone.utc)
    identity = build_agent_identity(AgentResponsibility.JURISDICTION_INTELLIGENCE)
    investigation_id = agent_input.investigation_id

    try:
        directory_result = context.run_reliable_tool(
            role=AgentResponsibility.JURISDICTION_INTELLIGENCE,
            tool_name="jurisdiction.lookup_official",
            investigation_id=investigation_id,
            provider_name="jurisdiction_registry",
            operation=lambda: (
                context.jurisdiction_adapter.lookup(
                    agent_input.area_of_interest,
                    investigation_id=investigation_id,
                )
                if context.jurisdiction_adapter is not None
                else None
            ),
        )
        now = datetime.now(timezone.utc)
        if directory_result is not None:
            authorities = tuple(
                AuthorityCandidate(
                    name=str(item["name"]),
                    role_description=str(item["role_description"]),
                    country=directory_result.country,
                    administrative_area=directory_result.administrative_area,
                    official_url=str(item["official_url"]) if item.get("official_url") else None,
                    public_record_system=(
                        str(item["public_record_system"])
                        if item.get("public_record_system")
                        else None
                    ),
                    publicly_accessible=item.get("publicly_accessible"),  # type: ignore[arg-type]
                    access_date=now,
                    verified=bool(directory_result.verified),
                )
                for item in directory_result.authorities
            )
            basis = (
                JurisdictionVerificationBasis.VERIFIED_OFFICIAL_SOURCE
                if directory_result.verified
                else JurisdictionVerificationBasis.INFERRED
            )
            profile = JurisdictionProfile(
                country=directory_result.country,
                administrative_area=directory_result.administrative_area,
                authorities=authorities,
                environmental_agencies=directory_result.environmental_agencies,
                public_record_systems=directory_result.public_record_systems,
                source_urls=directory_result.source_urls,
                access_dates=(now,),
                verification_basis=basis,
                uncertainty_notes=directory_result.uncertainty_notes,
            )
            context.authorize_tool(
                role=AgentResponsibility.JURISDICTION_INTELLIGENCE,
                tool_name="ledger.append_doc",
                investigation_id=investigation_id,
            )
            primary_url = directory_result.source_urls[0] if directory_result.source_urls else None
            doc_record = context.ledger.append(
                EvidenceRecord(
                    investigation_id=investigation_id,
                    evidence_type=EvidenceType.DOC,
                    provenance=SourceProvenance(
                        source="Official Jurisdiction Registry",
                        source_url=primary_url,
                        source_file_reference=(
                            None if primary_url else f"jurisdiction:{investigation_id}"
                        ),
                        retrieval_timestamp=now,
                        relevant_observation_date=now,
                    ),
                    observation_or_exact_text=(
                        f"Jurisdiction identified as {profile.country} / "
                        f"{profile.administrative_area} ({basis.value})."
                    ),
                    method_and_parameters={
                        "verification_basis": basis.value,
                        "source_urls": list(profile.source_urls),
                    },
                    structured_result=profile.model_dump(mode="json"),
                    verification_status=(
                        EvidenceVerificationStatus.VERIFIED
                        if directory_result.verified
                        else EvidenceVerificationStatus.UNVERIFIED
                    ),
                )
            )
            evidence_ids = (doc_record.evidence_id,)
            missing_ids = ()
            uncertainty = "; ".join(profile.uncertainty_notes) if profile.uncertainty_notes else None
        else:
            profile = JurisdictionProfile(
                country="UNDETERMINED",
                administrative_area="UNDETERMINED",
                authorities=(),
                environmental_agencies=(),
                public_record_systems=(),
                source_urls=(),
                access_dates=(now,),
                verification_basis=JurisdictionVerificationBasis.UNCERTAIN,
                uncertainty_notes=(
                    "No verified official administrative-boundary registry adapter was configured or matched; "
                    "jurisdiction and applicable laws cannot be inferred or borrowed from another country.",
                ),
            )
            missing_record = context.ledger.append(
                EvidenceRecord(
                    investigation_id=investigation_id,
                    evidence_type=EvidenceType.MISSING,
                    provenance=SourceProvenance(
                        source="EarthTrace Jurisdiction Intelligence Agent",
                        source_file_reference=f"jurisdiction-missing:{investigation_id}",
                        retrieval_timestamp=now,
                    ),
                    observation_or_exact_text=(
                        "Authoritative country and administrative jurisdiction records are unavailable."
                    ),
                    method_and_parameters={"verification_basis": "UNCERTAIN"},
                    structured_result=profile.model_dump(mode="json"),
                    verification_status=EvidenceVerificationStatus.MISSING,
                )
            )
            evidence_ids = ()
            missing_ids = (missing_record.evidence_id,)
            uncertainty = profile.uncertainty_notes[0]

        context.record_audit(
            investigation_id=investigation_id,
            actor=AgentResponsibility.JURISDICTION_INTELLIGENCE.value,
            actor_type=AuditActorType.AGENT,
            event_type=AuditEventType.AGENT_DECISION,
            evidence_ids=(*evidence_ids, *missing_ids),
            details={
                "country": profile.country,
                "verification_basis": profile.verification_basis.value,
            },
        )
        finding = StructuredFinding(
            finding=(
                f"Jurisdiction profile: {profile.country} / {profile.administrative_area} "
                f"[{profile.verification_basis.value}]."
            ),
            evidence_ids=(*evidence_ids, *missing_ids),
            uncertainty=uncertainty,
            limitations=(
                "Jurisdictional findings never apply another country's regulatory framework.",
            ),
            structured_details={"verification_basis": profile.verification_basis.value},
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            findings=(finding,),
            evidence_ids=(*evidence_ids, *missing_ids),
            uncertainty=uncertainty,
            limitations=finding.limitations,
            execution=build_execution_metadata(started_at),
        )
        return JurisdictionOutput(
            investigation_id=investigation_id,
            profile=profile,
            evidence_ids=evidence_ids,
            missing_evidence_ids=missing_ids,
            envelope=envelope,
        )
    except Exception as exc:
        agent_error = error_from_exception(
            exc, component=AgentResponsibility.JURISDICTION_INTELLIGENCE.value
        )
        fallback_profile = JurisdictionProfile(
            country="UNDETERMINED",
            administrative_area="UNDETERMINED",
            verification_basis=JurisdictionVerificationBasis.UNCERTAIN,
            uncertainty_notes=(f"Jurisdiction lookup failed: {agent_error.stable_code}",),
        )
        envelope = AgentOutputEnvelope(
            investigation_id=investigation_id,
            agent=identity,
            errors=(agent_error,),
            execution=build_execution_metadata(started_at),
        )
        return JurisdictionOutput(
            investigation_id=investigation_id,
            profile=fallback_profile,
            envelope=envelope,
        )
