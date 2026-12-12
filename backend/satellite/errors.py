"""Structured errors for satellite discovery and processing."""

from uuid import UUID

from shared.contracts import StandardError


class SatelliteServiceError(RuntimeError):
    """Raised when satellite discovery, retrieval, or processing fails."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        investigation_id: UUID | None = None,
        retryable: bool = False,
        details: dict[str, str | int | float | bool] | None = None,
    ) -> None:
        self.error = StandardError(
            code=code,
            message=message,
            retryable=retryable,
            component="satellite",
            investigation_id=investigation_id,
            details=details or {},
        )
        super().__init__(message)
