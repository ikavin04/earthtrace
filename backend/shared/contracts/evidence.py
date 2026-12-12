"""Evidence Ledger and provenance contracts."""

from enum import Enum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, JsonValue, model_validator

from .common import utc_datetime


class EvidenceType(str, Enum):
    OBS = "OBS"
    CALC = "CALC"
    DOC = "DOC"
    HYP = "HYP"
    MISSING = "MISSING"
    CONFLICT = "CONFLICT"
    HUMAN = "HUMAN"
    TOOL = "TOOL"


class EvidenceVerificationStatus(str, Enum):
    UNVERIFIED = "UNVERIFIED"
    VERIFIED = "VERIFIED"
    CONTRADICTED = "CONTRADICTED"
    MISSING = "MISSING"


class EvidenceRelationshipType(str, Enum):
    SUPPORTS = "SUPPORTS"
    CONTRADICTS = "CONTRADICTS"
    DERIVED_FROM = "DERIVED_FROM"
    SUPERSEDES = "SUPERSEDES"
    RELATED = "RELATED"


class EvidenceRelationship(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    related_evidence_id: UUID
    relationship_type: EvidenceRelationshipType


class SourceProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str = Field(min_length=1, max_length=500)
    source_url: HttpUrl | None = None
    source_file_reference: str | None = Field(default=None, min_length=1, max_length=500)
    retrieval_timestamp: utc_datetime
    relevant_observation_date: utc_datetime | None = None

    @model_validator(mode="after")
    def require_source_location(self) -> "SourceProvenance":
        if self.source_url is None and self.source_file_reference is None:
            raise ValueError("source_url or source_file_reference is required")
        return self


class EvidenceRecord(BaseModel):
    """Immutable evidence record for ledger append operations."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    evidence_id: UUID = Field(default_factory=uuid4)
    investigation_id: UUID
    evidence_type: EvidenceType
    provenance: SourceProvenance
    observation_or_exact_text: str = Field(min_length=1, max_length=10000)
    method_and_parameters: dict[str, JsonValue] = Field(default_factory=dict)
    structured_result: dict[str, JsonValue] = Field(default_factory=dict)
    verification_status: EvidenceVerificationStatus
    related_evidence_ids: tuple[UUID, ...] = Field(default_factory=tuple)
    relationships: tuple[EvidenceRelationship, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_type_status_and_references(self) -> "EvidenceRecord":
        if self.evidence_type == EvidenceType.MISSING:
            if self.verification_status not in {
                EvidenceVerificationStatus.MISSING,
                EvidenceVerificationStatus.UNVERIFIED,
            }:
                raise ValueError("MISSING evidence must be MISSING or UNVERIFIED")
        if (
            self.evidence_type == EvidenceType.HYP
            and self.verification_status == EvidenceVerificationStatus.VERIFIED
        ):
            raise ValueError("A hypothesis cannot be marked as verified evidence.")
        if self.evidence_id in self.related_evidence_ids:
            raise ValueError("Evidence cannot relate to itself.")
        if len(set(self.related_evidence_ids)) != len(self.related_evidence_ids):
            raise ValueError("related_evidence_ids must not contain duplicates.")
        relationship_ids = [item.related_evidence_id for item in self.relationships]
        if self.evidence_id in relationship_ids:
            raise ValueError("Evidence cannot relate to itself.")
        if len(set(relationship_ids)) != len(relationship_ids):
            raise ValueError("Each related evidence ID may have only one explicit relationship.")
        return self
