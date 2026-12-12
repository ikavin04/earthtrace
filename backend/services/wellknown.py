"""Wellknown REST client and EarthTrace discovery/verification adapter."""

from __future__ import annotations

from datetime import datetime, timezone
import ipaddress
import json
import os
from typing import Any
from urllib.parse import urlparse
from uuid import UUID, uuid4

from dotenv import load_dotenv
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from evidence.ledger import EvidenceLedger
from services.audit import AuditEventService
from services.reliability_supervisor import (
    CircuitBreakerConfig,
    FailureCategory,
    OperationContext,
    ReliabilityError,
    ReliabilitySupervisor,
    RetryPolicy,
)
from services.security_policy_supervisor import SecurityPolicySupervisor
from shared.contracts import (
    AuditActorType,
    AuditEvent,
    AuditEventType,
    EvidenceRecord,
    EvidenceRelationship,
    EvidenceRelationshipType,
    EvidenceType,
    EvidenceVerificationStatus,
    SourceProvenance,
    StandardError,
    WellknownCandidateRecord,
    WellknownCapabilityMapping,
    WellknownConfidence,
    WellknownDiscoveryResult,
    WellknownEndpointValidation,
    WellknownObservedStatus,
    WellknownProtocol,
    WellknownRecordKind,
    WellknownRequirementQuery,
    WellknownResolutionRecommendation,
)

load_dotenv()

WELLKNOWN_API_HOST = "wellknown.network"
WELLKNOWN_API_BASE_URL = "https://wellknown.network/api/v1"
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RESPONSE_BYTES = 2 * 1024 * 1024

DEFAULT_INVESTIGATION_CAPABILITY_NEEDS: tuple[WellknownRequirementQuery, ...] = (
    WellknownRequirementQuery(
        requirement_name="environmental_document_research",
        need="environmental documents search",
        protocols=(WellknownProtocol.MCP, WellknownProtocol.OPENAPI),
        require_live=True,
        remote_only=True,
        limit=5,
    ),
    WellknownRequirementQuery(
        requirement_name="geospatial_satellite_analysis",
        need="satellite imagery geospatial",
        protocols=(WellknownProtocol.MCP,),
        require_live=True,
        remote_only=True,
        limit=5,
    ),
    WellknownRequirementQuery(
        requirement_name="web_research_mcp",
        need="search the web and cite sources",
        protocols=(WellknownProtocol.MCP,),
        require_live=True,
        remote_only=True,
        limit=5,
    ),
)


class WellknownError(RuntimeError):
    """Structured error raised during Wellknown API communication or validation."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        investigation_id: UUID | None = None,
    ) -> None:
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.error = StandardError(
            code=code,
            message=message,
            retryable=retryable,
            component="wellknown",
            investigation_id=investigation_id,
        )
        super().__init__(message)


class _WireCapability(BaseModel):
    model_config = ConfigDict(extra="ignore")

    slug: str
    name: str | None = None
    confidence: float = 0.0
    provenance: str = "declared"


class _WireHit(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    handle: str
    name: str
    kind: WellknownRecordKind
    summary: str | None = None
    publisherName: str | None = None
    protocols: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    status: WellknownObservedStatus = WellknownObservedStatus.UNKNOWN
    statusReason: str | None = None
    lastObservedOkAt: datetime | None = None
    claimVerified: bool = False
    primaryEndpointUrl: str | None = None
    capabilities: list[_WireCapability] = Field(default_factory=list)
    score: float | None = None
    signals: dict[str, Any] = Field(default_factory=dict)
    callable: bool | None = None


class _WireSearchResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    query: str | None = None
    total: int = 0
    count: int = 0
    offset: int = 0
    results: list[_WireHit] = Field(default_factory=list)
    facets: dict[str, Any] = Field(default_factory=dict)
    tookMs: int | None = None


class _WireResolveRecommendation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    agent: str
    id: str
    endpoint: str | None = None
    confidence: WellknownConfidence = WellknownConfidence.UNVERIFIED
    basis: str | None = None


class _WireResolveResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    need: str
    recommendation: _WireResolveRecommendation | None = None
    candidates: list[_WireHit] = Field(default_factory=list)
    relaxedConstraints: list[str] = Field(default_factory=list)


class _WireAgentRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    handle: str
    url: str | None = None
    kind: WellknownRecordKind = WellknownRecordKind.AGENT
    declared: dict[str, Any] = Field(default_factory=dict)
    derived: dict[str, Any] = Field(default_factory=dict)
    observed: dict[str, Any] = Field(default_factory=dict)
    verification: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, Any] = Field(default_factory=dict)
    firstSeenAt: datetime | None = None
    updatedAt: datetime | None = None


class _WireStatusResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    handle: str
    status: WellknownObservedStatus = WellknownObservedStatus.UNKNOWN
    statusReason: str | None = None
    lastOkAt: datetime | None = None
    lastProbedAt: datetime | None = None
    reliability: dict[str, Any] = Field(default_factory=dict)
    receipts: dict[str, Any] = Field(default_factory=dict)
    observations: list[dict[str, Any]] = Field(default_factory=list)


def validate_discovered_endpoint(raw_endpoint: str | None) -> WellknownEndpointValidation:
    """Validate an untrusted external endpoint URL or local package specifier."""
    if not raw_endpoint or not raw_endpoint.strip():
        return WellknownEndpointValidation(
            raw_endpoint=raw_endpoint,
            safe_for_human_review=False,
            reason="No network endpoint advertised.",
        )
    candidate = raw_endpoint.strip()
    lower = candidate.lower()
    if lower.startswith(("npm:", "pypi:")):
        return WellknownEndpointValidation(
            raw_endpoint=candidate,
            scheme=lower.split(":", 1)[0],
            is_local_package=True,
            safe_for_human_review=False,
            reason="Local package identifier; not a remote HTTPS network service.",
        )

    parsed = urlparse(candidate)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme != "https":
        return WellknownEndpointValidation(
            raw_endpoint=candidate,
            scheme=scheme or None,
            host=host or None,
            safe_for_human_review=False,
            reason=f"Rejected non-HTTPS scheme '{scheme or 'missing'}'.",
        )
    if parsed.username or parsed.password:
        return WellknownEndpointValidation(
            raw_endpoint=candidate,
            scheme=scheme,
            host=host or None,
            safe_for_human_review=False,
            reason="Rejected endpoint URL containing embedded credentials.",
        )
    if not host:
        return WellknownEndpointValidation(
            raw_endpoint=candidate,
            scheme=scheme,
            safe_for_human_review=False,
            reason="Rejected endpoint URL missing hostname.",
        )
    if host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".internal")):
        return WellknownEndpointValidation(
            raw_endpoint=candidate,
            scheme=scheme,
            host=host,
            safe_for_human_review=False,
            reason=f"Rejected private/local hostname '{host}'.",
        )
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None and (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return WellknownEndpointValidation(
            raw_endpoint=candidate,
            scheme=scheme,
            host=host,
            safe_for_human_review=False,
            reason=f"Rejected private or non-routable IP endpoint '{host}'.",
        )
    return WellknownEndpointValidation(
        raw_endpoint=candidate,
        scheme=scheme,
        host=host,
        safe_for_human_review=True,
        reason="HTTPS public hostname validated for human review (not auto-executed).",
    )


def _ensure_trusted_wellknown_base_url(base_url: str) -> str:
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or host != WELLKNOWN_API_HOST:
        raise WellknownError(
            "WELLKNOWN.UNTRUSTED_HOST",
            f"Only HTTPS requests to {WELLKNOWN_API_HOST} are permitted.",
            retryable=False,
        )
    if parsed.username or parsed.password:
        raise WellknownError(
            "WELLKNOWN.UNTRUSTED_HOST",
            "Credentials in Wellknown base URL are prohibited.",
            retryable=False,
        )
    return base_url.rstrip("/")


class WellknownClient:
    """HTTPS-only REST client for the official Wellknown discovery API."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = WELLKNOWN_API_BASE_URL,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = _ensure_trusted_wellknown_base_url(base_url)
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        if max_response_bytes <= 0:
            raise ValueError("max_response_bytes must be positive.")
        raw_key = api_key if api_key is not None else os.getenv("WELLKNOWN_API_KEY", "")
        self._api_key = raw_key.strip() or None
        self.max_response_bytes = max_response_bytes
        headers: dict[str, str] = {"Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        self._client = httpx.Client(
            base_url=self.base_url,
            headers=headers,
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=False,
            transport=transport,
        )

    def __enter__(self) -> "WellknownClient":
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def search(
        self,
        query: str | None = None,
        *,
        capability: str | None = None,
        protocol: str | None = None,
        status: str | None = None,
        kind: str | None = None,
        category: str | None = None,
        remote: bool | None = None,
        claimed: bool | None = None,
        limit: int = 20,
        offset: int = 0,
        sort: str = "relevance",
    ) -> _WireSearchResponse:
        if limit < 1 or limit > 100 or offset < 0:
            raise ValueError("limit must be 1..100 and offset must be >= 0.")
        params: dict[str, str | int] = {"limit": limit, "offset": offset, "sort": sort}
        if query:
            params["q"] = query
        if capability:
            params["capability"] = capability
        if protocol:
            params["protocol"] = protocol
        if status:
            params["status"] = status
        if kind:
            params["kind"] = kind
        if category:
            params["category"] = category
        if remote is not None:
            params["remote"] = "true" if remote else "false"
        if claimed is not None:
            params["claimed"] = "true" if claimed else "false"
        payload = self._request("GET", "/search", params=params)
        try:
            return _WireSearchResponse.model_validate(payload)
        except ValidationError as exc:
            raise WellknownError(
                "WELLKNOWN.INVALID_RESPONSE",
                "Wellknown /search response failed schema validation.",
            ) from exc

    def resolve(
        self,
        need: str,
        *,
        protocols: tuple[WellknownProtocol, ...] = (),
        capabilities: tuple[str, ...] = (),
        require_live: bool = True,
        remote_only: bool = True,
        claimed_only: bool = False,
        limit: int = 5,
    ) -> _WireResolveResponse:
        if not need.strip():
            raise ValueError("need must not be empty.")
        if limit < 1 or limit > 20:
            raise ValueError("resolve limit must be 1..20.")
        body: dict[str, Any] = {
            "need": need,
            "requireLive": require_live,
            "remoteOnly": remote_only,
            "claimedOnly": claimed_only,
            "limit": limit,
        }
        if protocols:
            body["protocols"] = [p.value for p in protocols]
        if capabilities:
            body["capabilities"] = list(capabilities)
        payload = self._request("POST", "/resolve", json=body)
        try:
            return _WireResolveResponse.model_validate(payload)
        except ValidationError as exc:
            raise WellknownError(
                "WELLKNOWN.INVALID_RESPONSE",
                "Wellknown /resolve response failed schema validation.",
            ) from exc

    def get_agent(self, agent_id_or_handle: str) -> _WireAgentRecord:
        identifier = agent_id_or_handle.strip()
        if not identifier or "/" in identifier or ".." in identifier:
            raise ValueError("Invalid Wellknown agent handle or identifier.")
        payload = self._request("GET", f"/agents/{identifier}")
        try:
            return _WireAgentRecord.model_validate(payload)
        except ValidationError as exc:
            raise WellknownError(
                "WELLKNOWN.INVALID_RESPONSE",
                "Wellknown /agents/{id} response failed schema validation.",
            ) from exc

    def get_agent_status(self, agent_id_or_handle: str, *, limit: int = 10) -> _WireStatusResponse:
        identifier = agent_id_or_handle.strip()
        if not identifier or "/" in identifier or ".." in identifier:
            raise ValueError("Invalid Wellknown agent handle or identifier.")
        if limit < 1 or limit > 100:
            raise ValueError("status limit must be 1..100.")
        payload = self._request("GET", f"/agents/{identifier}/status", params={"limit": limit})
        try:
            return _WireStatusResponse.model_validate(payload)
        except ValidationError as exc:
            raise WellknownError(
                "WELLKNOWN.INVALID_RESPONSE",
                "Wellknown /agents/{id}/status response failed schema validation.",
            ) from exc

    def list_capabilities(self) -> dict[str, Any]:
        return self._request("GET", "/capabilities")

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str | int] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            response = self._client.request(method, path, params=params, json=json)
        except httpx.TimeoutException as exc:
            raise WellknownError(
                "WELLKNOWN.TIMEOUT",
                "Wellknown API request timed out.",
                retryable=True,
            ) from exc
        except httpx.RequestError as exc:
            raise WellknownError(
                "WELLKNOWN.REQUEST_FAILED",
                f"Wellknown API request failed ({type(exc).__name__}).",
                retryable=True,
            ) from exc

        if 300 <= response.status_code < 400:
            raise WellknownError(
                "WELLKNOWN.REDIRECT_BLOCKED",
                f"Wellknown API unexpected redirect ({response.status_code}) blocked.",
                retryable=False,
                status_code=response.status_code,
            )

        content_length_raw = response.headers.get("content-length")
        if content_length_raw is not None:
            try:
                declared_size = int(content_length_raw)
            except ValueError:
                declared_size = 0
            if declared_size > self.max_response_bytes:
                raise WellknownError(
                    "WELLKNOWN.RESPONSE_TOO_LARGE",
                    "Wellknown API response exceeded configured size limit.",
                    retryable=False,
                    status_code=response.status_code,
                )
        if len(response.content) > self.max_response_bytes:
            raise WellknownError(
                "WELLKNOWN.RESPONSE_TOO_LARGE",
                "Wellknown API response body exceeded configured size limit.",
                retryable=False,
                status_code=response.status_code,
            )

        if response.is_error:
            retry_after = _parse_retry_after(response.headers)
            message = f"Wellknown API returned HTTP {response.status_code}."
            try:
                err_json = response.json()
                err_obj = err_json.get("error") if isinstance(err_json, dict) else None
                if isinstance(err_obj, dict) and err_obj.get("message"):
                    message = str(err_obj["message"])
            except ValueError:
                pass
            if self._api_key:
                message = message.replace(self._api_key, "[REDACTED]")
            retryable = response.status_code == 429 or response.status_code >= 500
            code = (
                "WELLKNOWN.RATE_LIMITED"
                if response.status_code == 429
                else "WELLKNOWN.AUTH_FAILED"
                if response.status_code in {401, 403}
                else "WELLKNOWN.NOT_FOUND"
                if response.status_code == 404
                else "WELLKNOWN.API_ERROR"
            )
            raise WellknownError(
                code,
                message,
                retryable=retryable,
                status_code=response.status_code,
                retry_after_seconds=retry_after,
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise WellknownError(
                "WELLKNOWN.INVALID_RESPONSE",
                "Wellknown API returned malformed JSON.",
                retryable=False,
                status_code=response.status_code,
            ) from exc
        if not isinstance(payload, dict):
            raise WellknownError(
                "WELLKNOWN.INVALID_RESPONSE",
                "Wellknown API JSON payload must be an object.",
                retryable=False,
                status_code=response.status_code,
            )
        return payload


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after")
    if not raw:
        return None
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    return value if value >= 0 else None


def _classify_wellknown_exception(
    exc: Exception,
) -> tuple[FailureCategory, str, float | None]:
    if isinstance(exc, WellknownError):
        code = exc.error.code
        if exc.status_code == 429 or code == "WELLKNOWN.RATE_LIMITED":
            return FailureCategory.RATE_LIMITED, code, exc.retry_after_seconds
        if exc.status_code in {401, 403}:
            return FailureCategory.AUTHENTICATION, code, None
        if exc.status_code == 400 or code in {"WELLKNOWN.INVALID_RESPONSE", "WELLKNOWN.RESPONSE_TOO_LARGE"}:
            return FailureCategory.INVALID_OUTPUT, code, None
        if code == "WELLKNOWN.TIMEOUT":
            return FailureCategory.TIMEOUT, code, None
        if code in {"WELLKNOWN.REDIRECT_BLOCKED", "WELLKNOWN.UNTRUSTED_HOST"}:
            return FailureCategory.POLICY_DENIED, code, None
        if exc.retryable:
            return FailureCategory.TRANSIENT, code, exc.retry_after_seconds
        return FailureCategory.PERMANENT, code, None
    if isinstance(exc, ValueError):
        return FailureCategory.INVALID_INPUT, "WELLKNOWN.INVALID_INPUT", None
    return FailureCategory.UNKNOWN, "WELLKNOWN.UNKNOWN", None


class WellknownDiscoveryService:
    """EarthTrace adapter for discovering, resolving, verifying, and auditing Wellknown agents."""

    def __init__(
        self,
        *,
        ledger: EvidenceLedger,
        audit: AuditEventService,
        security: SecurityPolicySupervisor,
        reliability: ReliabilitySupervisor,
        client_factory: type[WellknownClient] | Any = WellknownClient,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        self._ledger = ledger
        self._audit = audit
        self._security = security
        self._reliability = reliability
        self._client_factory = client_factory
        self._retry_policy = retry_policy or RetryPolicy(
            max_attempts=3,
            base_delay_seconds=0.1,
            max_delay_seconds=2.0,
            max_elapsed_seconds=15.0,
            max_retry_after_seconds=5.0,
            jitter_fraction=0.0,
            timeout_seconds=15.0,
        )
        self._reliability.circuit_breaker(
            "wellknown_api",
            CircuitBreakerConfig(failure_threshold=4, recovery_timeout_seconds=30.0),
        )

    def discover_investigation_capabilities(
        self,
        investigation_id: UUID,
        queries: tuple[WellknownRequirementQuery, ...] = DEFAULT_INVESTIGATION_CAPABILITY_NEEDS,
        *,
        verify_top_status: bool = True,
    ) -> WellknownDiscoveryResult:
        """Resolve and verify external capabilities without ever auto-executing discovered agents."""
        now = datetime.now(timezone.utc)
        recommendations: list[WellknownResolutionRecommendation] = []
        created_evidence_ids: list[UUID] = []
        missing_evidence_ids: list[UUID] = []

        with self._client_factory() as client:
            for query in queries:
                try:
                    resolved, _ = self._reliability.execute_with_recovery(
                        OperationContext(
                            operation_name=f"wellknown.resolve:{query.requirement_name}",
                            component="wellknown",
                            investigation_id=investigation_id,
                            provider_name="wellknown_api",
                        ),
                        lambda q=query: client.resolve(
                            q.need,
                            protocols=q.protocols,
                            capabilities=q.capabilities,
                            require_live=q.require_live,
                            remote_only=q.remote_only,
                            claimed_only=q.claimed_only,
                            limit=q.limit,
                        ),
                        policy=self._retry_policy,
                        classifier=_classify_wellknown_exception,
                    )
                except (ReliabilityError, WellknownError, Exception) as exc:
                    missing_record = self._ledger.append(
                        EvidenceRecord(
                            investigation_id=investigation_id,
                            evidence_type=EvidenceType.MISSING,
                            provenance=SourceProvenance(
                                source="Wellknown Discovery API",
                                source_url=f"{WELLKNOWN_API_BASE_URL}/resolve",
                                retrieval_timestamp=datetime.now(timezone.utc),
                            ),
                            observation_or_exact_text=(
                                f"Wellknown discovery unavailable for capability requirement "
                                f"'{query.requirement_name}': {exc}"
                            ),
                            method_and_parameters={
                                "requirement_name": query.requirement_name,
                                "require_live": query.require_live,
                            },
                            structured_result={"requirement_name": query.requirement_name},
                            verification_status=EvidenceVerificationStatus.MISSING,
                        )
                    )
                    missing_evidence_ids.append(missing_record.evidence_id)
                    recommendations.append(
                        WellknownResolutionRecommendation(
                            requirement_name=query.requirement_name,
                            need=query.need,
                            require_live=query.require_live,
                            evidence_ids=(missing_record.evidence_id,),
                        )
                    )
                    continue

                candidates = tuple(
                    self._to_candidate_record(
                        hit=hit,
                        investigation_id=investigation_id,
                        agent_detail=None,
                        status_detail=None,
                    )
                    for hit in resolved.candidates
                )

                rec_obj = resolved.recommendation
                status_detail: _WireStatusResponse | None = None
                agent_detail: _WireAgentRecord | None = None
                if rec_obj is not None and verify_top_status:
                    try:
                        agent_detail, _ = self._reliability.execute_with_recovery(
                            OperationContext(
                                operation_name=f"wellknown.get_agent:{rec_obj.id}",
                                component="wellknown",
                                investigation_id=investigation_id,
                                provider_name="wellknown_api",
                            ),
                            lambda aid=rec_obj.id: client.get_agent(aid),
                            policy=self._retry_policy,
                            classifier=_classify_wellknown_exception,
                        )
                    except Exception:
                        agent_detail = None
                    try:
                        status_detail, _ = self._reliability.execute_with_recovery(
                            OperationContext(
                                operation_name=f"wellknown.get_status:{rec_obj.id}",
                                component="wellknown",
                                investigation_id=investigation_id,
                                provider_name="wellknown_api",
                            ),
                            lambda aid=rec_obj.id: client.get_agent_status(aid, limit=5),
                            policy=self._retry_policy,
                            classifier=_classify_wellknown_exception,
                        )
                    except Exception:
                        status_detail = None

                if rec_obj is not None and candidates:
                    top_hit = next((h for h in resolved.candidates if h.id == rec_obj.id), resolved.candidates[0])
                    enriched_top = self._to_candidate_record(
                        hit=top_hit,
                        investigation_id=investigation_id,
                        agent_detail=agent_detail,
                        status_detail=status_detail,
                    )
                    candidates = tuple(
                        enriched_top if c.agent_id == enriched_top.agent_id else c for c in candidates
                    )

                rec_endpoint = rec_obj.endpoint if rec_obj is not None else None
                endpoint_check = validate_discovered_endpoint(rec_endpoint)
                basis_text = rec_obj.basis if rec_obj is not None else None
                if basis_text:
                    basis_scan = self._security.inspect_untrusted_document(
                        text=basis_text,
                        source_reference=f"wellknown:resolve:{query.requirement_name}",
                        investigation_id=investigation_id,
                    )
                    safe_basis = basis_scan.data_only_text
                else:
                    safe_basis = None

                if not candidates and rec_obj is None:
                    missing_rec = self._ledger.append(
                        EvidenceRecord(
                            investigation_id=investigation_id,
                            evidence_type=EvidenceType.MISSING,
                            provenance=SourceProvenance(
                                source="Wellknown Discovery API",
                                source_url=f"{WELLKNOWN_API_BASE_URL}/resolve",
                                retrieval_timestamp=datetime.now(timezone.utc),
                            ),
                            observation_or_exact_text=(
                                f"No Wellknown candidate satisfied requirement '{query.requirement_name}' "
                                f"(require_live={query.require_live})."
                            ),
                            verification_status=EvidenceVerificationStatus.MISSING,
                        )
                    )
                    missing_evidence_ids.append(missing_rec.evidence_id)
                    recommendations.append(
                        WellknownResolutionRecommendation(
                            requirement_name=query.requirement_name,
                            need=query.need,
                            require_live=query.require_live,
                            relaxed_constraints=tuple(resolved.relaxedConstraints),
                            evidence_ids=(missing_rec.evidence_id,),
                        )
                    )
                    continue

                obs_id = uuid4()
                tool_id = uuid4()
                verified_status = status_detail.status if status_detail else (
                    candidates[0].observed_status if candidates else None
                )
                obs_timestamp = (
                    (status_detail.lastProbedAt if status_detail else None)
                    or (status_detail.lastOkAt if status_detail else None)
                    or datetime.now(timezone.utc)
                )
                top_candidate = candidates[0]
                obs_record = EvidenceRecord(
                    evidence_id=obs_id,
                    investigation_id=investigation_id,
                    evidence_type=EvidenceType.OBS,
                    provenance=SourceProvenance(
                        source="Wellknown Network Availability Index",
                        source_url=f"https://wellknown.network/api/v1/agents/{top_candidate.handle}/status",
                        retrieval_timestamp=datetime.now(timezone.utc),
                        relevant_observation_date=obs_timestamp,
                    ),
                    observation_or_exact_text=(
                        f"Observed Wellknown status '{verified_status.value if verified_status else 'unknown'}' for "
                        f"{top_candidate.handle} ({top_candidate.agent_id}); "
                        f"claim_verified={top_candidate.claim_verified}. "
                        "Publisher-declared capabilities remain unverified third-party claims."
                    ),
                    method_and_parameters={
                        "requirement_name": query.requirement_name,
                        "require_live": query.require_live,
                        "endpoint_validation": endpoint_check.model_dump(mode="json"),
                    },
                    structured_result={
                        "declared": top_candidate.declared_block,
                        "derived": top_candidate.derived_block,
                        "observed": {
                            **top_candidate.observed_block,
                            "status": verified_status.value if verified_status else None,
                            "last_ok_at": status_detail.lastOkAt.isoformat() if status_detail and status_detail.lastOkAt else None,
                            "last_probed_at": status_detail.lastProbedAt.isoformat() if status_detail and status_detail.lastProbedAt else None,
                        },
                        "trust_verified": False,
                    },
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                )
                tool_record = EvidenceRecord(
                    evidence_id=tool_id,
                    investigation_id=investigation_id,
                    evidence_type=EvidenceType.TOOL,
                    provenance=SourceProvenance(
                        source="EarthTrace Wellknown Discovery Adapter",
                        source_url=f"{WELLKNOWN_API_BASE_URL}/resolve",
                        retrieval_timestamp=datetime.now(timezone.utc),
                    ),
                    observation_or_exact_text=(
                        f"Resolved {len(candidates)} Wellknown candidate(s) for '{query.requirement_name}'. "
                        f"Recommended: {rec_obj.agent if rec_obj else top_candidate.handle} "
                        f"(confidence={rec_obj.confidence.value if rec_obj else 'unverified'}; human review required)."
                    ),
                    method_and_parameters={
                        "query": query.model_dump(mode="json"),
                        "relaxed_constraints": list(resolved.relaxedConstraints),
                    },
                    structured_result={
                        "requirement_name": query.requirement_name,
                        "recommended_agent_id": rec_obj.id if rec_obj else top_candidate.agent_id,
                        "recommended_handle": rec_obj.agent if rec_obj else top_candidate.handle,
                        "endpoint_safe_for_human_review": endpoint_check.safe_for_human_review,
                        "auto_executed": False,
                        "candidate_count": len(candidates),
                    },
                    verification_status=EvidenceVerificationStatus.UNVERIFIED,
                    related_evidence_ids=(obs_id,),
                    relationships=(
                        EvidenceRelationship(
                            related_evidence_id=obs_id,
                            relationship_type=EvidenceRelationshipType.SUPPORTS,
                        ),
                    ),
                )
                persisted = self._ledger.append_bundle((obs_record, tool_record))
                ev_ids = tuple(item.evidence_id for item in persisted)
                created_evidence_ids.extend(ev_ids)

                recommendations.append(
                    WellknownResolutionRecommendation(
                        requirement_name=query.requirement_name,
                        need=query.need,
                        require_live=query.require_live,
                        recommended_agent_id=rec_obj.id if rec_obj else top_candidate.agent_id,
                        recommended_handle=rec_obj.agent if rec_obj else top_candidate.handle,
                        recommended_endpoint=rec_endpoint if endpoint_check.safe_for_human_review else None,
                        confidence=rec_obj.confidence if rec_obj else WellknownConfidence.UNVERIFIED,
                        basis=safe_basis,
                        verified_status=verified_status,
                        verified_last_probed_at=status_detail.lastProbedAt if status_detail else None,
                        verified_last_ok_at=(
                            (status_detail.lastOkAt if status_detail else None)
                            or top_candidate.last_observed_ok_at
                        ),
                        relaxed_constraints=tuple(resolved.relaxedConstraints),
                        candidates=candidates,
                        human_review_required_before_use=True,
                        auto_executed=False,
                        evidence_ids=ev_ids,
                    )
                )

        self._audit.append(
            AuditEvent(
                investigation_id=investigation_id,
                actor="wellknown_discovery_service",
                actor_type=AuditActorType.SERVICE,
                event_type=AuditEventType.TOOL_EXECUTED,
                evidence_ids=tuple((*created_evidence_ids, *missing_evidence_ids)),
                details={
                    "queries_executed": len(queries),
                    "recommendations_count": len(recommendations),
                    "auto_executed": False,
                },
            )
        )
        return WellknownDiscoveryResult(
            investigation_id=investigation_id,
            discovered_at=now,
            recommendations=tuple(recommendations),
            evidence_ids=tuple(created_evidence_ids),
            missing_evidence_ids=tuple(missing_evidence_ids),
        )

    def _to_candidate_record(
        self,
        *,
        hit: _WireHit,
        investigation_id: UUID,
        agent_detail: _WireAgentRecord | None,
        status_detail: _WireStatusResponse | None,
    ) -> WellknownCandidateRecord:
        injection_patterns: list[str] = []
        safe_summary: str | None = None
        if hit.summary:
            scan = self._security.inspect_untrusted_document(
                text=hit.summary,
                source_reference=f"wellknown:agent:{hit.handle}:summary",
                investigation_id=investigation_id,
            )
            safe_summary = scan.data_only_text
            injection_patterns.extend(f.pattern_id for f in scan.findings)
        if hit.statusReason:
            status_scan = self._security.inspect_untrusted_document(
                text=hit.statusReason,
                source_reference=f"wellknown:agent:{hit.handle}:statusReason",
                investigation_id=investigation_id,
            )
            safe_reason: str | None = status_scan.data_only_text
            injection_patterns.extend(f.pattern_id for f in status_scan.findings)
        else:
            safe_reason = None
        if agent_detail and agent_detail.declared.get("description"):
            desc_scan = self._security.inspect_untrusted_document(
                text=str(agent_detail.declared["description"]),
                source_reference=f"wellknown:agent:{hit.handle}:declared.description",
                investigation_id=investigation_id,
            )
            injection_patterns.extend(f.pattern_id for f in desc_scan.findings)

        endpoint_validation = validate_discovered_endpoint(hit.primaryEndpointUrl)
        valid_protocols = tuple(
            WellknownProtocol(p)
            for p in hit.protocols
            if p in {item.value for item in WellknownProtocol}
        )
        derived_caps = tuple(
            WellknownCapabilityMapping(
                slug=c.slug,
                name=c.name or c.slug,
                confidence=c.confidence,
                provenance=c.provenance,
            )
            for c in hit.capabilities
        )
        declared_block = (
            json.loads(json.dumps(agent_detail.declared, default=str))
            if agent_detail is not None
            else {
                "name": hit.name,
                "summary": safe_summary,
                "protocols": [p.value for p in valid_protocols],
                "categories": hit.categories,
                "primary_endpoint_url": hit.primaryEndpointUrl,
            }
        )
        if "description" in declared_block and declared_block["description"]:
            declared_block["description"] = self._security.inspect_untrusted_document(
                text=str(declared_block["description"]),
                source_reference=f"wellknown:agent:{hit.handle}:declared_block",
                investigation_id=investigation_id,
            ).data_only_text

        derived_block = (
            json.loads(json.dumps(agent_detail.derived, default=str))
            if agent_detail is not None
            else {"capabilities": [c.model_dump(mode="json") for c in derived_caps]}
        )
        observed_block = (
            json.loads(json.dumps(agent_detail.observed, default=str))
            if agent_detail is not None
            else {
                "status": (status_detail.status if status_detail else hit.status).value,
                "status_reason": safe_reason,
                "last_observed_ok_at": (
                    hit.lastObservedOkAt.isoformat() if hit.lastObservedOkAt else None
                ),
            }
        )
        return WellknownCandidateRecord(
            agent_id=hit.id,
            handle=hit.handle,
            name=hit.name,
            kind=hit.kind,
            publisher_name=hit.publisherName,
            declared_summary=safe_summary,
            declared_protocols=valid_protocols,
            declared_categories=tuple(hit.categories),
            derived_capabilities=derived_caps,
            observed_status=status_detail.status if status_detail else hit.status,
            observed_status_reason=safe_reason,
            last_observed_ok_at=(
                (status_detail.lastOkAt if status_detail else None) or hit.lastObservedOkAt
            ),
            last_probed_at=status_detail.lastProbedAt if status_detail else None,
            claim_verified=hit.claimVerified,
            callable=hit.callable,
            primary_endpoint_url=hit.primaryEndpointUrl,
            endpoint_validation=endpoint_validation,
            score=hit.score,
            signals=json.loads(json.dumps(hit.signals, default=str)),
            prompt_injection_detected=bool(injection_patterns),
            injection_pattern_ids=tuple(dict.fromkeys(injection_patterns)),
            declared_block=declared_block,
            derived_block=derived_block,
            observed_block=observed_block,
        )
