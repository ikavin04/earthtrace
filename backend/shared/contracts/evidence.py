"""Evidence Ledger and provenance contracts."""

from enum import Enum
from uuid import UUID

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

    evidence_id: UUID
    evidence_type: EvidenceType
    provenance: SourceProvenance
    observation_or_exact_text: str = Field(min_length=1, max_length=10000)
    method_and_parameters: dict[str, JsonValue] = Field(default_factory=dict)
    verification_status: EvidenceVerificationStatus
    related_evidence_ids: tuple[UUID, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def missing_evidence_must_be_explicit(self) -> "EvidenceRecord":
        if self.evidence_type == EvidenceType.MISSING:
            if self.verification_status not in {
                EvidenceVerificationStatus.MISSING,
                EvidenceVerificationStatus.UNVERIFIED,
            }:
                raise ValueError("MISSING evidence must be MISSING or UNVERIFIED")
        return self
