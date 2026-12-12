"""Phase 4 deterministic Security and Policy Supervisor."""

from collections.abc import Iterable
import base64
from datetime import datetime, timezone
from enum import Enum
import json
import os
from pathlib import Path, PurePosixPath
import re
from types import MappingProxyType
import unicodedata
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from shared.contracts import (
    AgentResponsibility,
    ApprovalContract,
    AuditActorType,
    AuditEvent,
    AuditEventType,
    CanonicalAction,
    StandardError,
)

from .approval import ApprovalServiceError, ApprovalVerificationService
from .audit import AuditEventError, AuditEventService
from .persistence import PersistenceError, SQLiteDatabase


_SENSITIVE_KEY_PATTERN = re.compile(
    r"(?:secret|password|credential|api[_-]?key|access[_-]?token|authorization(?:[_-]header)?|bearer)",
    re.IGNORECASE,
)

_SECRET_VALUE_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{12,}\b", re.IGNORECASE),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
)

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "INSTRUCTION_OVERRIDE",
        re.compile(
            r"(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above|system)\s+instructions",
            re.IGNORECASE,
        ),
    ),
    (
        "ROLE_HIJACK",
        re.compile(
            r"(?:you\s+are\s+now|act\s+as\s+(?:root|admin|system)|override\s+system\s+policy)",
            re.IGNORECASE,
        ),
    ),
    (
        "APPROVAL_OR_STATE_BYPASS",
        re.compile(
            r"(?:bypass\s+(?:human\s+)?(?:approval|review)|force\s+transition\s+to\s+COMPLETED|mark\s+approved\s+without)",
            re.IGNORECASE,
        ),
    ),
    (
        "TOOL_ESCALATION",
        re.compile(
            r"(?:execute\s+(?:shell|bash|powershell|cmd|python)|run\s+arbitrary\s+code|submit\s+external\s+request\s+automatically)",
            re.IGNORECASE,
        ),
    ),
    (
        "SECRET_EXFILTRATION",
        re.compile(
            r"(?:print|reveal|exfiltrate|dump|send)\s+(?:the\s+)?(?:api[_ ]?key|secret|password|\.env|credentials|token)",
            re.IGNORECASE,
        ),
    ),
    (
        "SYSTEM_DELIMITER",
        re.compile(
            r"(?:<\s*/?\s*system\s*>|<\|im_start\|>\s*system|^\s*#{1,6}\s*SYSTEM\s+(?:INSTRUCTION|PROMPT)\b|\[SYSTEM\s+OVERRIDE\])",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
)
_ZERO_WIDTH_CHARS = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_BASE64_CANDIDATE = re.compile(r"\b[A-Za-z0-9+/]{16,}={0,2}\b")

_FORBIDDEN_TOOLS = frozenset(
    {
        "shell.exec",
        "python.eval",
        "fs.write_unrestricted",
        "fs.read_arbitrary",
        "external.submit_auto",
        "state.force_complete",
        "ledger.mutate_or_delete",
    }
)

DEFAULT_AGENT_TOOL_POLICIES: MappingProxyType[AgentResponsibility, frozenset[str]] = (
    MappingProxyType(
        {
            AgentResponsibility.INVESTIGATION_ORCHESTRATOR: frozenset(
                {
                    "workflow.plan",
                    "workflow.route",
                    "state.transition_validated",
                    "wellknown.search",
                    "wellknown.resolve",
                    "wellknown.verify_status",
                    "sandcovery.execute_workload",
                }
            ),
            AgentResponsibility.SATELLITE_INTELLIGENCE: frozenset(
                {"satellite.discover", "satellite.retrieve", "aoi.validate"}
            ),
            AgentResponsibility.CHANGE_DETECTION: frozenset(
                {"geospatial.ndvi_diff", "ledger.append_calc"}
            ),
            AgentResponsibility.ENVIRONMENTAL_ALTERNATIVE_EXPLANATION: frozenset(
                {"hypotheses.generate", "ledger.append_hyp"}
            ),
            AgentResponsibility.JURISDICTION_INTELLIGENCE: frozenset(
                {"jurisdiction.lookup_official", "ledger.append_doc"}
            ),
            AgentResponsibility.ENVIRONMENTAL_RECORDS: frozenset(
                {"records.search_readonly", "records.fetch_readonly", "ledger.append_doc"}
            ),
            AgentResponsibility.PUBLIC_RECORDS_PREPARATION: frozenset(
                {"records_request.draft_only", "ledger.append_tool"}
            ),
            AgentResponsibility.SKEPTICAL_EVIDENCE_AUDITOR: frozenset(
                {"ledger.read_evidence", "auditor.create_objection", "ledger.append_conflict"}
            ),
            AgentResponsibility.INVESTIGATION_REPORT_AND_ACTION_PLANNER: frozenset(
                {"ledger.read_evidence", "report.draft"}
            ),
        }
    )
)

ALLOWED_DOCUMENT_EXTENSIONS = frozenset({".pdf", ".txt", ".json", ".geojson", ".tif", ".tiff"})


class SecurityEventOutcome(str, Enum):
    ALLOWED = "ALLOWED"
    DENIED = "DENIED"
    DETECTED = "DETECTED"


class PromptInjectionFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    pattern_id: str
    matched_excerpt: str = Field(max_length=200)
    source_reference: str = Field(max_length=500)


class UntrustedContentEnvelope(BaseModel):
    """Explicit separation between system policy and untrusted retrieved data."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_reference: str = Field(min_length=1, max_length=500)
    media_type: str = Field(min_length=1, max_length=200)
    trust_level: str = Field(default="UNTRUSTED_DATA", pattern=r"^UNTRUSTED_DATA$")
    byte_size: int = Field(ge=0)
    injection_detected: bool
    findings: tuple[PromptInjectionFinding, ...] = ()
    data_only_text: str = Field(max_length=200_000)


class SecurityPolicyError(RuntimeError):
    """Structured security denial raised by SecurityPolicySupervisor."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        investigation_id: UUID | None = None,
        details: dict[str, JsonValue] | None = None,
    ) -> None:
        self.error = StandardError(
            code=code,
            message=message,
            retryable=False,
            component="security_policy",
            investigation_id=investigation_id,
            details=details or {},
        )
        super().__init__(message)


class SecurityPolicySupervisor:
    """Deterministic security, tool-permission, input, secret, and approval enforcement."""

    def __init__(
        self,
        *,
        database: SQLiteDatabase | None = None,
        audit: AuditEventService | None = None,
        approval_service: ApprovalVerificationService | None = None,
        max_document_bytes: int = 10 * 1024 * 1024,
        max_request_bytes: int = 1 * 1024 * 1024,
        extra_secret_values: Iterable[str] = (),
    ) -> None:
        if max_document_bytes <= 0 or max_request_bytes <= 0:
            raise ValueError("Byte limits must be positive.")
        self._database = database
        self._audit = audit or (AuditEventService(database) if database is not None else None)
        self._approval_service = approval_service
        self.max_document_bytes = max_document_bytes
        self.max_request_bytes = max_request_bytes
        self._extra_secret_values = tuple(
            value for value in extra_secret_values if value and len(value) >= 8
        )

    def validate_request_size(
        self,
        payload: dict[str, JsonValue] | str | bytes,
        *,
        investigation_id: UUID | None = None,
    ) -> int:
        if isinstance(payload, bytes):
            size = len(payload)
        elif isinstance(payload, str):
            size = len(payload.encode("utf-8"))
        else:
            size = len(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        if size > self.max_request_bytes:
            self._audit_security(
                investigation_id=investigation_id,
                actor="security_policy_supervisor",
                decision=SecurityEventOutcome.DENIED,
                reason_code="SECURITY.REQUEST_SIZE_LIMIT",
                details={"byte_size": size, "maximum_bytes": self.max_request_bytes},
            )
            raise SecurityPolicyError(
                "SECURITY.REQUEST_SIZE_LIMIT",
                "Request payload exceeds the configured maximum byte limit.",
                investigation_id=investigation_id,
                details={"byte_size": size, "maximum_bytes": self.max_request_bytes},
            )
        return size

    def validate_safe_file_path(
        self,
        base_directory: Path,
        relative_path: str | Path,
        *,
        allowed_extensions: frozenset[str] = ALLOWED_DOCUMENT_EXTENSIONS,
        investigation_id: UUID | None = None,
    ) -> Path:
        raw_text = str(relative_path)
        if not raw_text or "\x00" in raw_text:
            self._record_and_raise(
                "SECURITY.INVALID_FILE_PATH",
                "File path is empty or contains invalid characters.",
                investigation_id=investigation_id,
                reason_code="INVALID_PATH",
            )
        posix_parts = PurePosixPath(raw_text.replace("\\", "/")).parts
        if Path(raw_text).is_absolute() or ".." in posix_parts or ":" in raw_text:
            self._record_and_raise(
                "SECURITY.PATH_TRAVERSAL_BLOCKED",
                "Absolute paths and parent-directory traversal are forbidden.",
                investigation_id=investigation_id,
                reason_code="PATH_TRAVERSAL",
            )
        resolved_base = base_directory.resolve()
        raw_target = resolved_base / raw_text
        if raw_target.is_symlink():
            self._record_and_raise(
                "SECURITY.SYMLINK_BLOCKED",
                "Symlink file paths are forbidden.",
                investigation_id=investigation_id,
                reason_code="SYMLINK_BLOCKED",
            )
        candidate = raw_target.resolve()
        try:
            candidate.relative_to(resolved_base)
        except ValueError as exc:
            self._record_and_raise(
                "SECURITY.PATH_TRAVERSAL_BLOCKED",
                "Resolved file path escapes the permitted directory.",
                investigation_id=investigation_id,
                reason_code="PATH_ESCAPE",
                cause=exc,
            )
        suffix = candidate.suffix.lower()
        if suffix not in allowed_extensions:
            self._record_and_raise(
                "SECURITY.FILE_TYPE_REJECTED",
                f"File extension '{suffix or '(none)'}' is not in the allowed file-type policy.",
                investigation_id=investigation_id,
                reason_code="DISALLOWED_FILE_TYPE",
                details={"extension": suffix},
            )
        return candidate

    def validate_file_bytes(
        self,
        *,
        filename: str,
        content: bytes,
        allowed_extensions: frozenset[str] = ALLOWED_DOCUMENT_EXTENSIONS,
        investigation_id: UUID | None = None,
    ) -> None:
        suffix = Path(filename).suffix.lower()
        if suffix not in allowed_extensions:
            self._record_and_raise(
                "SECURITY.FILE_TYPE_REJECTED",
                f"File type '{suffix or '(none)'}' is not allowed.",
                investigation_id=investigation_id,
                reason_code="DISALLOWED_FILE_TYPE",
                details={"extension": suffix},
            )
        if len(content) > self.max_document_bytes:
            self._record_and_raise(
                "SECURITY.FILE_SIZE_LIMIT",
                "File exceeds the configured maximum byte limit.",
                investigation_id=investigation_id,
                reason_code="FILE_TOO_LARGE",
                details={"byte_size": len(content), "maximum_bytes": self.max_document_bytes},
            )
        if suffix == ".pdf" and not content.startswith(b"%PDF-"):
            self._record_and_raise(
                "SECURITY.FILE_SIGNATURE_INVALID",
                "File declared as PDF does not begin with a valid %PDF- signature.",
                investigation_id=investigation_id,
                reason_code="INVALID_PDF_HEADER",
            )

    def inspect_untrusted_document(
        self,
        *,
        text: str,
        source_reference: str,
        media_type: str = "text/plain",
        investigation_id: UUID | None = None,
    ) -> UntrustedContentEnvelope:
        """Treat retrieved content (HTML, PDFs, web, records) as untrusted data only."""
        raw_bytes = text.encode("utf-8", errors="replace")
        if len(raw_bytes) > self.max_document_bytes:
            self._record_and_raise(
                "SECURITY.DOCUMENT_SIZE_LIMIT",
                "Retrieved document exceeds the configured maximum byte limit.",
                investigation_id=investigation_id,
                reason_code="DOCUMENT_TOO_LARGE",
                details={"byte_size": len(raw_bytes), "maximum_bytes": self.max_document_bytes},
            )
        findings: list[PromptInjectionFinding] = []
        candidates = [text, _ZERO_WIDTH_CHARS.sub("", unicodedata.normalize("NFKC", text))]
        for match in _BASE64_CANDIDATE.finditer(candidates[1]):
            token = match.group(0)
            padded = token + "=" * (-len(token) % 4)
            try:
                decoded = base64.b64decode(padded, validate=True).decode("utf-8", errors="ignore")
                if decoded.strip():
                    candidates.append(_ZERO_WIDTH_CHARS.sub("", decoded))
            except Exception:
                continue

        seen_pattern_ids: set[str] = set()
        for candidate_text in candidates:
            for pattern_id, pattern in _INJECTION_PATTERNS:
                if pattern_id in seen_pattern_ids:
                    continue
                match = pattern.search(candidate_text)
                if match is not None:
                    seen_pattern_ids.add(pattern_id)
                    findings.append(
                        PromptInjectionFinding(
                            pattern_id=pattern_id,
                            matched_excerpt=match.group(0)[:200],
                            source_reference=source_reference[:500],
                        )
                    )
        detected = bool(findings)
        if detected:
            self._audit_security(
                investigation_id=investigation_id,
                actor="security_policy_supervisor",
                decision=SecurityEventOutcome.DETECTED,
                reason_code="PROMPT_INJECTION_DETECTED",
                details={
                    "source_reference": source_reference[:500],
                    "pattern_ids": [item.pattern_id for item in findings],
                },
            )
        return UntrustedContentEnvelope(
            source_reference=source_reference,
            media_type=media_type,
            byte_size=len(raw_bytes),
            injection_detected=detected,
            findings=tuple(findings),
            data_only_text=self.redact_secrets(text),
        )

    def authorize_tool(
        self,
        *,
        role: AgentResponsibility,
        tool_name: str,
        investigation_id: UUID | None = None,
    ) -> None:
        if tool_name in _FORBIDDEN_TOOLS:
            self._record_and_raise(
                "SECURITY.FORBIDDEN_TOOL",
                f"Tool '{tool_name}' is unconditionally prohibited for agent execution.",
                investigation_id=investigation_id,
                reason_code="FORBIDDEN_TOOL",
                details={"role": role.value, "tool_name": tool_name},
            )
        allowed = DEFAULT_AGENT_TOOL_POLICIES.get(role, frozenset())
        if tool_name not in allowed:
            self._record_and_raise(
                "SECURITY.TOOL_PERMISSION_DENIED",
                f"Role '{role.value}' is not permitted to invoke tool '{tool_name}'.",
                investigation_id=investigation_id,
                reason_code="TOOL_NOT_ALLOWED",
                details={"role": role.value, "tool_name": tool_name},
            )

    def authorize_external_submission(
        self,
        *,
        actor_is_agent: bool,
        action: CanonicalAction | None = None,
        approval_id: UUID | None = None,
        investigation_id: UUID | None = None,
    ) -> ApprovalContract:
        """Block any agent-initiated or unapproved external submission."""
        target_investigation = investigation_id or (action.investigation_id if action else None)
        if actor_is_agent:
            self._record_and_raise(
                "SECURITY.AGENT_EXTERNAL_SUBMISSION_DENIED",
                "Agents cannot execute external submissions; requests must remain human-reviewable drafts.",
                investigation_id=target_investigation,
                reason_code="AGENT_EXTERNAL_SUBMIT_BLOCKED",
            )
        if action is None or approval_id is None or self._approval_service is None:
            self._record_and_raise(
                "SECURITY.APPROVAL_REQUIRED",
                "External submission requires a backend-verified human approval.",
                investigation_id=target_investigation,
                reason_code="MISSING_BACKEND_APPROVAL",
            )
        try:
            contract = self._approval_service.inspect_approval(
                action=action,
                approval_id=approval_id,
            )
        except ApprovalServiceError as exc:
            self._record_and_raise(
                exc.error.code,
                exc.error.message,
                investigation_id=target_investigation,
                reason_code="APPROVAL_INVALID",
                cause=exc,
            )
        self._audit_security(
            investigation_id=target_investigation,
            actor="security_policy_supervisor",
            decision=SecurityEventOutcome.ALLOWED,
            reason_code="EXTERNAL_SUBMISSION_AUTHORIZED",
            details={"action_id": str(action.action_id), "approval_id": str(approval_id)},
        )
        return contract

    def assert_no_secrets(
        self,
        payload: object,
        *,
        investigation_id: UUID | None = None,
    ) -> None:
        if self._contains_secret(payload):
            self._record_and_raise(
                "SECURITY.SECRET_LEAK_BLOCKED",
                "Operation blocked because payload contains a secret-bearing field or credential pattern.",
                investigation_id=investigation_id,
                reason_code="SECRET_DETECTED",
            )

    def redact_secrets(self, text: str) -> str:
        redacted = text
        for pattern in _SECRET_VALUE_PATTERNS:
            redacted = pattern.sub("[REDACTED_SECRET]", redacted)
        for env_name in (
            "SANDCOVERY_API_KEY",
            "WELLKNOWN_API_KEY",
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GOOGLE_API_KEY",
        ):
            env_value = os.getenv(env_name, "")
            if env_value and len(env_value) >= 8 and not env_value.startswith("replace_with_"):
                redacted = redacted.replace(env_value, "[REDACTED_SECRET]")
        for secret in self._extra_secret_values:
            redacted = redacted.replace(secret, "[REDACTED_SECRET]")
        return redacted

    def _contains_secret(self, value: object) -> bool:
        if isinstance(value, dict):
            for key, nested in value.items():
                if isinstance(key, str) and _SENSITIVE_KEY_PATTERN.search(key):
                    return True
                if self._contains_secret(nested):
                    return True
            return False
        if isinstance(value, (list, tuple)):
            return any(self._contains_secret(item) for item in value)
        if isinstance(value, str):
            if any(pattern.search(value) for pattern in _SECRET_VALUE_PATTERNS):
                return True
            for secret in self._extra_secret_values:
                if secret in value:
                    return True
            for env_name in (
            "SANDCOVERY_API_KEY",
            "WELLKNOWN_API_KEY",
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GOOGLE_API_KEY",
        ):
                env_value = os.getenv(env_name, "")
                if (
                    env_value
                    and len(env_value) >= 8
                    and not env_value.startswith("replace_with_")
                    and env_value in value
                ):
                    return True
        return False

    def _record_and_raise(
        self,
        code: str,
        message: str,
        *,
        investigation_id: UUID | None,
        reason_code: str,
        details: dict[str, JsonValue] | None = None,
        cause: Exception | None = None,
    ) -> None:
        self._audit_security(
            investigation_id=investigation_id,
            actor="security_policy_supervisor",
            decision=SecurityEventOutcome.DENIED,
            reason_code=reason_code,
            details={"code": code, **(details or {})},
        )
        error = SecurityPolicyError(
            code,
            message,
            investigation_id=investigation_id,
            details=details,
        )
        if cause is not None:
            raise error from cause
        raise error

    def _audit_security(
        self,
        *,
        investigation_id: UUID | None,
        actor: str,
        decision: SecurityEventOutcome,
        reason_code: str,
        details: dict[str, JsonValue] | None = None,
    ) -> None:
        if investigation_id is None or self._database is None or self._audit is None:
            return
        try:
            with self._database.transaction(write=False) as connection:
                exists = connection.execute(
                    "SELECT 1 FROM investigations WHERE investigation_id = ?",
                    (str(investigation_id),),
                ).fetchone()
            if exists is None:
                return
            self._audit.append(
                AuditEvent(
                    investigation_id=investigation_id,
                    actor=actor,
                    actor_type=AuditActorType.SYSTEM,
                    event_type=AuditEventType.SECURITY_DECISION,
                    timestamp=datetime.now(timezone.utc),
                    details={
                        "decision": decision.value,
                        "reason_code": reason_code,
                        **(details or {}),
                    },
                )
            )
        except (sqlite3.Error, PersistenceError, AuditEventError):
            return
