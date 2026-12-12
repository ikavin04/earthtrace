"""Standard structured error contract."""

from pydantic import BaseModel, ConfigDict, Field
from pydantic import JsonValue
from uuid import UUID


class StandardError(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str = Field(min_length=1, max_length=100, pattern=r"^[A-Z][A-Z0-9_.-]*$")
    message: str = Field(min_length=1, max_length=2000)
    retryable: bool
    component: str = Field(min_length=1, max_length=200)
    investigation_id: UUID | None = None
    details: dict[str, JsonValue] = Field(default_factory=dict)
