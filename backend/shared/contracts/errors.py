"""Standard structured error contract."""

import re
from pydantic import BaseModel, ConfigDict, Field, field_validator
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

    @field_validator("details")
    @classmethod
    def reject_secret_fields(cls, details: dict[str, JsonValue]) -> dict[str, JsonValue]:
        sensitive = re.compile(
            r"(?:secret|password|credential|api[_-]?key|access[_-]?token|authorization(?:[_-]header)?)$",
            re.IGNORECASE,
        )

        def check(value: object) -> None:
            if isinstance(value, dict):
                for key, nested in value.items():
                    if sensitive.search(key):
                        raise ValueError("error details must not contain secret-bearing fields")
                    check(nested)
            elif isinstance(value, list):
                for nested in value:
                    check(nested)

        check(details)
        return details
