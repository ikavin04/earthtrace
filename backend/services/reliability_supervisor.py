"""Phase 4 Reliability and Recovery Supervisor."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
import math
import random
import sqlite3
import threading
import time
from typing import TypeVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from shared.contracts import (
    AuditActorType,
    AuditEvent,
    AuditEventType,
    StandardError,
)

from .audit import AuditEventError, AuditEventService
from .persistence import PersistenceError, SQLiteDatabase


_T = TypeVar("_T")


class FailureCategory(str, Enum):
    TRANSIENT = "TRANSIENT"
    PERMANENT = "PERMANENT"
    AUTHENTICATION = "AUTHENTICATION"
    AUTHORIZATION = "AUTHORIZATION"
    RATE_LIMITED = "RATE_LIMITED"
    INVALID_INPUT = "INVALID_INPUT"
    INVALID_OUTPUT = "INVALID_OUTPUT"
    TIMEOUT = "TIMEOUT"
    RESOURCE_LIMIT = "RESOURCE_LIMIT"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    PERSISTENCE_FAILURE = "PERSISTENCE_FAILURE"
    POLICY_DENIED = "POLICY_DENIED"
    CANCELLED = "CANCELLED"
    UNKNOWN = "UNKNOWN"


_NON_RETRYABLE_CATEGORIES = frozenset(
    {
        FailureCategory.PERMANENT,
        FailureCategory.AUTHENTICATION,
        FailureCategory.AUTHORIZATION,
        FailureCategory.INVALID_INPUT,
        FailureCategory.INVALID_OUTPUT,
        FailureCategory.POLICY_DENIED,
        FailureCategory.CANCELLED,
        FailureCategory.RESOURCE_LIMIT,
    }
)


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class RetryPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    max_attempts: int = Field(default=3, ge=1, le=10)
    base_delay_seconds: float = Field(default=0.25, ge=0.0, le=30.0)
    max_delay_seconds: float = Field(default=4.0, ge=0.0, le=60.0)
    max_elapsed_seconds: float = Field(default=30.0, gt=0.0, le=600.0)
    max_retry_after_seconds: float = Field(default=30.0, ge=0.0, le=300.0)
    jitter_fraction: float = Field(default=0.0, ge=0.0, le=0.5)
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=300.0)


class CircuitBreakerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    failure_threshold: int = Field(default=3, ge=1, le=50)
    recovery_timeout_seconds: float = Field(default=30.0, gt=0.0, le=3600.0)
    half_open_max_calls: int = Field(default=1, ge=1, le=10)


class CircuitBreakerSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider_name: str
    state: CircuitState
    consecutive_failures: int
    opened_at_monotonic: float | None = None
    half_open_calls: int = 0


class ExecutionAttemptRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt_number: int = Field(ge=1)
    succeeded: bool
    failure_category: FailureCategory | None = None
    error_code: str | None = None
    retry_delay_seconds: float | None = None
    duration_seconds: float = Field(ge=0.0)


class OperationContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_name: str = Field(min_length=1, max_length=200)
    component: str = Field(min_length=1, max_length=200)
    investigation_id: UUID
    correlation_id: UUID = Field(default_factory=uuid4)
    provider_name: str | None = Field(default=None, max_length=200)
    consequential: bool = False
    idempotency_key: str | None = Field(default=None, max_length=256)
    allow_synthetic_fallback: bool = False


class RecoveryDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_name: str
    investigation_id: UUID
    correlation_id: UUID
    succeeded: bool
    attempts: tuple[ExecutionAttemptRecord, ...]
    final_category: FailureCategory | None = None
    fallback_used: bool = False
    fallback_source: str | None = None
    fallback_reason: str | None = None
    partial_tasks_completed: tuple[str, ...] = ()
    partial_tasks_failed: tuple[str, ...] = ()
    remaining_work: tuple[str, ...] = ()
    persisted_evidence_ids: tuple[UUID, ...] = ()
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ReliabilityError(RuntimeError):
    """Structured reliability failure raised after bounded recovery checks."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        category: FailureCategory,
        retryable: bool,
        component: str,
        investigation_id: UUID | None = None,
        correlation_id: UUID | None = None,
        attempts: tuple[ExecutionAttemptRecord, ...] = (),
        details: dict[str, JsonValue] | None = None,
    ) -> None:
        merged_details: dict[str, JsonValue] = {
            "category": category.value,
            "attempt_count": len(attempts),
            **(details or {}),
        }
        if correlation_id is not None:
            merged_details["correlation_id"] = str(correlation_id)
        self.category = category
        self.attempts = attempts
        self.error = StandardError(
            code=code,
            message=message,
            retryable=retryable,
            component=component,
            investigation_id=investigation_id,
            details=merged_details,
        )
        super().__init__(message)


@dataclass
class RetryableOperationError(RuntimeError):
    """Explicitly classified operation failure passed to ReliabilitySupervisor."""

    code: str
    message: str
    category: FailureCategory
    retry_after_seconds: float | None = None
    details: dict[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        super().__init__(self.message)


class CircuitBreaker:
    """Thread-safe provider circuit breaker with CLOSED, OPEN, and HALF_OPEN states."""

    def __init__(
        self,
        provider_name: str,
        config: CircuitBreakerConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.provider_name = provider_name
        self.config = config or CircuitBreakerConfig()
        self._clock = clock
        self._lock = threading.Lock()
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._half_open_calls = 0

    def snapshot(self) -> CircuitBreakerSnapshot:
        with self._lock:
            return CircuitBreakerSnapshot(
                provider_name=self.provider_name,
                state=self._current_state_locked(),
                consecutive_failures=self._consecutive_failures,
                opened_at_monotonic=self._opened_at,
                half_open_calls=self._half_open_calls,
            )

    def allow_request(self) -> bool:
        with self._lock:
            state = self._current_state_locked()
            if state == CircuitState.CLOSED:
                return True
            if state == CircuitState.OPEN:
                return False
            if self._half_open_calls >= self.config.half_open_max_calls:
                return False
            self._half_open_calls += 1
            return True

    def record_success(self) -> None:
        with self._lock:
            self._state = CircuitState.CLOSED
            self._consecutive_failures = 0
            self._opened_at = None
            self._half_open_calls = 0

    def record_failure(self, *, count_towards_breaker: bool = True) -> None:
        if not count_towards_breaker:
            return
        with self._lock:
            state = self._current_state_locked()
            self._consecutive_failures += 1
            if state == CircuitState.HALF_OPEN or (
                self._consecutive_failures >= self.config.failure_threshold
            ):
                self._state = CircuitState.OPEN
                self._opened_at = self._clock()
                self._half_open_calls = 0

    def _current_state_locked(self) -> CircuitState:
        if self._state == CircuitState.OPEN and self._opened_at is not None:
            elapsed = self._clock() - self._opened_at
            if elapsed >= self.config.recovery_timeout_seconds:
                self._state = CircuitState.HALF_OPEN
                self._half_open_calls = 0
        return self._state


class ReliabilitySupervisor:
    """Cross-cutting retry, timeout, circuit-breaker, idempotency, and partial-success controller."""

    def __init__(
        self,
        *,
        database: SQLiteDatabase | None = None,
        audit: AuditEventService | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        random_fn: Callable[[], float] = random.random,
    ) -> None:
        self._database = database
        self._audit = audit or (AuditEventService(database) if database is not None else None)
        self._clock = clock
        self._sleep = sleep
        self._random = random_fn
        self._breakers: dict[str, CircuitBreaker] = {}
        self._breakers_lock = threading.Lock()

    def circuit_breaker(
        self,
        provider_name: str,
        config: CircuitBreakerConfig | None = None,
    ) -> CircuitBreaker:
        with self._breakers_lock:
            breaker = self._breakers.get(provider_name)
            if breaker is None:
                breaker = CircuitBreaker(provider_name, config=config, clock=self._clock)
                self._breakers[provider_name] = breaker
            return breaker

    def execute_with_recovery(
        self,
        context: OperationContext,
        operation: Callable[[], _T],
        *,
        policy: RetryPolicy | None = None,
        classifier: Callable[[Exception], tuple[FailureCategory, str, float | None]] | None = None,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> tuple[_T, RecoveryDecision]:
        active_policy = policy or RetryPolicy()
        if context.consequential and not context.idempotency_key:
            raise ReliabilityError(
                "RELIABILITY.IDEMPOTENCY_KEY_REQUIRED",
                "Consequential operations require an idempotency key before execution.",
                category=FailureCategory.INVALID_INPUT,
                retryable=False,
                component=context.component,
                investigation_id=context.investigation_id,
                correlation_id=context.correlation_id,
            )
        breaker = (
            self.circuit_breaker(context.provider_name)
            if context.provider_name
            else None
        )
        attempts: list[ExecutionAttemptRecord] = []
        started_monotonic = self._clock()
        last_category = FailureCategory.UNKNOWN
        last_code = "RELIABILITY.EXECUTION_FAILED"
        last_message = "Operation failed."

        for attempt in range(1, active_policy.max_attempts + 1):
            if cancellation_check is not None and cancellation_check():
                self._audit_recovery(
                    context,
                    succeeded=False,
                    category=FailureCategory.CANCELLED,
                    attempts=tuple(attempts),
                    reason="Operation cancelled before attempt.",
                )
                raise ReliabilityError(
                    "RELIABILITY.CANCELLED",
                    "Operation aborted because the investigation was cancelled.",
                    category=FailureCategory.CANCELLED,
                    retryable=False,
                    component=context.component,
                    investigation_id=context.investigation_id,
                    correlation_id=context.correlation_id,
                    attempts=tuple(attempts),
                )

            if breaker is not None and not breaker.allow_request():
                self._audit_recovery(
                    context,
                    succeeded=False,
                    category=FailureCategory.PROVIDER_UNAVAILABLE,
                    attempts=tuple(attempts),
                    reason="Circuit breaker open.",
                )
                raise ReliabilityError(
                    "RELIABILITY.CIRCUIT_OPEN",
                    f"Provider '{context.provider_name}' circuit breaker is open.",
                    category=FailureCategory.PROVIDER_UNAVAILABLE,
                    retryable=True,
                    component=context.component,
                    investigation_id=context.investigation_id,
                    correlation_id=context.correlation_id,
                    attempts=tuple(attempts),
                    details={"provider": context.provider_name},
                )

            attempt_start = self._clock()
            try:
                value = self._invoke_with_timeout(operation, active_policy.timeout_seconds)
                attempt_duration = max(0.0, self._clock() - attempt_start)
                attempts.append(
                    ExecutionAttemptRecord(
                        attempt_number=attempt,
                        succeeded=True,
                        duration_seconds=attempt_duration,
                    )
                )
                if breaker is not None:
                    breaker.record_success()
                decision = RecoveryDecision(
                    operation_name=context.operation_name,
                    investigation_id=context.investigation_id,
                    correlation_id=context.correlation_id,
                    succeeded=True,
                    attempts=tuple(attempts),
                )
                if attempt > 1:
                    self._audit_recovery(
                        context,
                        succeeded=True,
                        category=None,
                        attempts=tuple(attempts),
                        reason="Operation recovered after bounded retry.",
                    )
                return value, decision
            except Exception as exc:
                attempt_duration = max(0.0, self._clock() - attempt_start)
                category, code, retry_after = self._classify_exception(exc, classifier)
                last_category = category
                last_code = code
                last_message = str(exc) or code
                breaker_counts = category in {
                    FailureCategory.TRANSIENT,
                    FailureCategory.RATE_LIMITED,
                    FailureCategory.TIMEOUT,
                    FailureCategory.PROVIDER_UNAVAILABLE,
                }
                if breaker is not None:
                    breaker.record_failure(count_towards_breaker=breaker_counts)

                if category in _NON_RETRYABLE_CATEGORIES:
                    attempts.append(
                        ExecutionAttemptRecord(
                            attempt_number=attempt,
                            succeeded=False,
                            failure_category=category,
                            error_code=code,
                            duration_seconds=attempt_duration,
                        )
                    )
                    self._audit_recovery(
                        context,
                        succeeded=False,
                        category=category,
                        attempts=tuple(attempts),
                        reason=f"Non-retryable failure: {code}",
                    )
                    raise ReliabilityError(
                        code,
                        last_message,
                        category=category,
                        retryable=False,
                        component=context.component,
                        investigation_id=context.investigation_id,
                        correlation_id=context.correlation_id,
                        attempts=tuple(attempts),
                    ) from exc

                if retry_after is not None and retry_after > active_policy.max_retry_after_seconds:
                    attempts.append(
                        ExecutionAttemptRecord(
                            attempt_number=attempt,
                            succeeded=False,
                            failure_category=FailureCategory.RATE_LIMITED,
                            error_code="RELIABILITY.RETRY_AFTER_EXCEEDED",
                            duration_seconds=attempt_duration,
                        )
                    )
                    self._audit_recovery(
                        context,
                        succeeded=False,
                        category=FailureCategory.RATE_LIMITED,
                        attempts=tuple(attempts),
                        reason="Documented Retry-After exceeded retry budget.",
                    )
                    raise ReliabilityError(
                        "RELIABILITY.RETRY_AFTER_EXCEEDED",
                        "Provider Retry-After delay exceeds configured retry budget.",
                        category=FailureCategory.RATE_LIMITED,
                        retryable=True,
                        component=context.component,
                        investigation_id=context.investigation_id,
                        correlation_id=context.correlation_id,
                        attempts=tuple(attempts),
                        details={"retry_after_seconds": retry_after},
                    ) from exc

                elapsed = max(0.0, self._clock() - started_monotonic)
                if attempt >= active_policy.max_attempts or elapsed >= active_policy.max_elapsed_seconds:
                    attempts.append(
                        ExecutionAttemptRecord(
                            attempt_number=attempt,
                            succeeded=False,
                            failure_category=category,
                            error_code=code,
                            duration_seconds=attempt_duration,
                        )
                    )
                    break

                delay = self._compute_delay(
                    attempt=attempt,
                    policy=active_policy,
                    retry_after=retry_after,
                    elapsed=elapsed,
                )
                attempts.append(
                    ExecutionAttemptRecord(
                        attempt_number=attempt,
                        succeeded=False,
                        failure_category=category,
                        error_code=code,
                        retry_delay_seconds=delay,
                        duration_seconds=attempt_duration,
                    )
                )
                if delay > 0:
                    self._sleep(delay)

        self._audit_recovery(
            context,
            succeeded=False,
            category=last_category,
            attempts=tuple(attempts),
            reason=f"Retry budget exhausted: {last_code}",
        )
        raise ReliabilityError(
            last_code,
            last_message,
            category=last_category,
            retryable=last_category not in _NON_RETRYABLE_CATEGORIES,
            component=context.component,
            investigation_id=context.investigation_id,
            correlation_id=context.correlation_id,
            attempts=tuple(attempts),
        )

    def execute_idempotent(
        self,
        context: OperationContext,
        request_payload: dict[str, JsonValue],
        operation: Callable[[], dict[str, JsonValue]],
    ) -> dict[str, JsonValue]:
        """Execute a consequential operation at most once per stable key and payload."""
        if not context.idempotency_key:
            raise ReliabilityError(
                "RELIABILITY.IDEMPOTENCY_KEY_REQUIRED",
                "Idempotent execution requires a non-empty operation key.",
                category=FailureCategory.INVALID_INPUT,
                retryable=False,
                component=context.component,
                investigation_id=context.investigation_id,
                correlation_id=context.correlation_id,
            )
        if self._database is None:
            raise ReliabilityError(
                "RELIABILITY.PERSISTENCE_UNAVAILABLE",
                "Idempotent execution requires durable SQLite persistence.",
                category=FailureCategory.PERSISTENCE_FAILURE,
                retryable=False,
                component=context.component,
                investigation_id=context.investigation_id,
                correlation_id=context.correlation_id,
            )
        canonical = json.dumps(
            request_payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        request_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            with self._database.transaction() as connection:
                existing = connection.execute(
                    "SELECT status, request_hash, result_json, error_code "
                    "FROM operation_executions WHERE operation_key = ?",
                    (context.idempotency_key,),
                ).fetchone()
                if existing is not None:
                    if existing["request_hash"] != request_hash:
                        raise ReliabilityError(
                            "RELIABILITY.IDEMPOTENCY_CONFLICT",
                            "Idempotency key was reused with different request parameters.",
                            category=FailureCategory.INVALID_INPUT,
                            retryable=False,
                            component=context.component,
                            investigation_id=context.investigation_id,
                            correlation_id=context.correlation_id,
                        )
                    status = existing["status"]
                    if status == "COMPLETED" and existing["result_json"] is not None:
                        return json.loads(existing["result_json"])
                    if status in {"IN_PROGRESS", "UNKNOWN"}:
                        raise ReliabilityError(
                            "RELIABILITY.UNCERTAIN_OUTCOME_BLOCKED",
                            "Prior execution is in progress or has an uncertain outcome; automatic retry is blocked.",
                            category=FailureCategory.PERMANENT,
                            retryable=False,
                            component=context.component,
                            investigation_id=context.investigation_id,
                            correlation_id=context.correlation_id,
                        )
                    connection.execute(
                        "UPDATE operation_executions SET status = 'IN_PROGRESS', "
                        "attempt_count = attempt_count + 1, updated_at = ? "
                        "WHERE operation_key = ?",
                        (now_iso, context.idempotency_key),
                    )
                else:
                    connection.execute(
                        """
                        INSERT INTO operation_executions (
                            operation_key, investigation_id, operation_type, request_hash,
                            status, attempt_count, started_at, updated_at
                        ) VALUES (?, ?, ?, ?, 'IN_PROGRESS', 1, ?, ?)
                        """,
                        (
                            context.idempotency_key,
                            str(context.investigation_id),
                            context.operation_name,
                            request_hash,
                            now_iso,
                            now_iso,
                        ),
                    )
        except ReliabilityError:
            raise
        except (sqlite3.Error, PersistenceError) as exc:
            raise ReliabilityError(
                "RELIABILITY.PERSISTENCE_FAILURE",
                "Could not reserve idempotent operation execution.",
                category=FailureCategory.PERSISTENCE_FAILURE,
                retryable=False,
                component=context.component,
                investigation_id=context.investigation_id,
                correlation_id=context.correlation_id,
            ) from exc

        try:
            result = operation()
            serialized = json.dumps(
                result,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
        except Exception as exc:
            category, code, _ = self._classify_exception(exc, None)
            terminal_status = "UNKNOWN" if category == FailureCategory.TIMEOUT else "FAILED"
            self._update_operation_record(
                context.idempotency_key,
                status=terminal_status,
                result_json=None,
                error_code=code,
            )
            self._audit_recovery(
                context,
                succeeded=False,
                category=category,
                attempts=(),
                reason=f"Idempotent operation ended in {terminal_status}: {code}",
            )
            raise ReliabilityError(
                code,
                str(exc) or code,
                category=category,
                retryable=False,
                component=context.component,
                investigation_id=context.investigation_id,
                correlation_id=context.correlation_id,
            ) from exc

        self._update_operation_record(
            context.idempotency_key,
            status="COMPLETED",
            result_json=serialized,
            error_code=None,
        )
        return json.loads(serialized)

    def execute_with_verified_fallback(
        self,
        context: OperationContext,
        primary: Callable[[], _T],
        *,
        fallback: Callable[[], _T] | None = None,
        fallback_source: str | None = None,
        fallback_is_synthetic: bool = False,
        policy: RetryPolicy | None = None,
    ) -> tuple[_T, RecoveryDecision]:
        """Run primary operation and fall back only to a verified non-synthetic alternative."""
        try:
            return self.execute_with_recovery(context, primary, policy=policy)
        except ReliabilityError as primary_error:
            if fallback is None or not fallback_source:
                raise
            if fallback_is_synthetic and not context.allow_synthetic_fallback:
                raise ReliabilityError(
                    "RELIABILITY.SYNTHETIC_FALLBACK_FORBIDDEN",
                    "Synthetic or fabricated data cannot be used as fallback for real investigation evidence.",
                    category=FailureCategory.POLICY_DENIED,
                    retryable=False,
                    component=context.component,
                    investigation_id=context.investigation_id,
                    correlation_id=context.correlation_id,
                    attempts=primary_error.attempts,
                ) from primary_error
            value = fallback()
            decision = RecoveryDecision(
                operation_name=context.operation_name,
                investigation_id=context.investigation_id,
                correlation_id=context.correlation_id,
                succeeded=True,
                attempts=primary_error.attempts,
                final_category=primary_error.category,
                fallback_used=True,
                fallback_source=fallback_source,
                fallback_reason=primary_error.error.code,
            )
            self._audit_recovery(
                context,
                succeeded=True,
                category=primary_error.category,
                attempts=primary_error.attempts,
                reason=f"Verified fallback used: {fallback_source}",
            )
            return value, decision

    def _update_operation_record(
        self,
        operation_key: str,
        *,
        status: str,
        result_json: str | None,
        error_code: str | None,
    ) -> None:
        if self._database is None:
            return
        with self._database.transaction() as connection:
            connection.execute(
                """
                UPDATE operation_executions
                SET status = ?, result_json = ?, error_code = ?, updated_at = ?
                WHERE operation_key = ?
                """,
                (
                    status,
                    result_json,
                    error_code,
                    datetime.now(timezone.utc).isoformat(),
                    operation_key,
                ),
            )

    def _invoke_with_timeout(
        self,
        operation: Callable[[], _T],
        timeout_seconds: float | None,
    ) -> _T:
        if timeout_seconds is None:
            return operation()
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(operation)
        try:
            return future.result(timeout=timeout_seconds)
        except FutureTimeoutError as exc:
            future.cancel()
            raise RetryableOperationError(
                code="RELIABILITY.TIMEOUT",
                message=f"Operation exceeded timeout of {timeout_seconds}s.",
                category=FailureCategory.TIMEOUT,
            ) from exc
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _classify_exception(
        exc: Exception,
        classifier: Callable[[Exception], tuple[FailureCategory, str, float | None]] | None,
    ) -> tuple[FailureCategory, str, float | None]:
        if isinstance(exc, RetryableOperationError):
            return exc.category, exc.code, exc.retry_after_seconds
        if isinstance(exc, ReliabilityError):
            return exc.category, exc.error.code, None
        if classifier is not None:
            return classifier(exc)
        if isinstance(exc, TimeoutError):
            return FailureCategory.TIMEOUT, "RELIABILITY.TIMEOUT", None
        if isinstance(exc, (sqlite3.Error, PersistenceError)):
            return FailureCategory.PERSISTENCE_FAILURE, "RELIABILITY.PERSISTENCE_FAILURE", None
        if isinstance(exc, ValueError):
            return FailureCategory.INVALID_INPUT, "RELIABILITY.INVALID_INPUT", None
        error_obj = getattr(exc, "error", None)
        if isinstance(error_obj, StandardError):
            code = error_obj.code
            if "AUTH" in code or "UNAUTHENTICATED" in code:
                return FailureCategory.AUTHENTICATION, code, None
            if "RATE" in code or "RETRY_AFTER" in code:
                return FailureCategory.RATE_LIMITED, code, None
            if "TIMEOUT" in code:
                return FailureCategory.TIMEOUT, code, None
            if "LIMIT" in code or "TOO_LARGE" in code:
                return FailureCategory.RESOURCE_LIMIT, code, None
            if "INVALID" in code or "MISMATCH" in code or "MISSING" in code:
                return FailureCategory.INVALID_INPUT, code, None
            if error_obj.retryable:
                return FailureCategory.TRANSIENT, code, None
            return FailureCategory.PERMANENT, code, None
        return FailureCategory.UNKNOWN, "RELIABILITY.UNKNOWN_ERROR", None

    def _compute_delay(
        self,
        *,
        attempt: int,
        policy: RetryPolicy,
        retry_after: float | None,
        elapsed: float,
    ) -> float:
        if retry_after is not None and math.isfinite(retry_after) and retry_after >= 0:
            delay = min(retry_after, policy.max_retry_after_seconds)
        else:
            delay = min(
                policy.base_delay_seconds * (2 ** (attempt - 1)),
                policy.max_delay_seconds,
            )
            if policy.jitter_fraction > 0 and delay > 0:
                jitter = delay * policy.jitter_fraction * self._random()
                delay = min(policy.max_delay_seconds, delay + jitter)
        remaining_budget = max(0.0, policy.max_elapsed_seconds - elapsed)
        return min(delay, remaining_budget)

    def _audit_recovery(
        self,
        context: OperationContext,
        *,
        succeeded: bool,
        category: FailureCategory | None,
        attempts: tuple[ExecutionAttemptRecord, ...],
        reason: str,
    ) -> None:
        if self._database is None or self._audit is None:
            return
        try:
            with self._database.transaction(write=False) as connection:
                exists = connection.execute(
                    "SELECT 1 FROM investigations WHERE investigation_id = ?",
                    (str(context.investigation_id),),
                ).fetchone()
            if exists is None:
                return
            self._audit.append(
                AuditEvent(
                    investigation_id=context.investigation_id,
                    actor="reliability_supervisor",
                    actor_type=AuditActorType.SYSTEM,
                    event_type=AuditEventType.FAILURE_AND_RECOVERY,
                    correlation_id=context.correlation_id,
                    details={
                        "operation_name": context.operation_name,
                        "component": context.component,
                        "succeeded": succeeded,
                        "category": category.value if category else None,
                        "attempt_count": len(attempts),
                        "reason": reason,
                    },
                )
            )
        except (sqlite3.Error, PersistenceError, AuditEventError):
            return
