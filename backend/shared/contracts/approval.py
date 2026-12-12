"""Backend approval and action-binding contracts."""

import re
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from .common import utc_datetime


ACTION_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class ApprovalDecision(str, Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class CanonicalAction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action_id: UUID
    investigation_id: UUID
    action_type: str = Field(min_length=1, max_length=200)
    canonical_parameters: dict[str, JsonValue] = Field(default_factory=dict)
    action_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ApprovalContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    approval_id: UUID
    investigation_id: UUID
    action_id: UUID
    action_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision: ApprovalDecision
    reviewer_identity: str = Field(min_length=1, max_length=200)
    timestamp: utc_datetime
    expires_at: utc_datetime

    @model_validator(mode="after")
    def validate_validity_period(self) -> "ApprovalContract":
        if self.expires_at <= self.timestamp:
            raise ValueError("expires_at must be later than timestamp")
        return self
