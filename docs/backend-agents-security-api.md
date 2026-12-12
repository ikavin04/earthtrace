# EarthTrace Phase 3 & Phase 4 Backend Documentation

## 1. Current Implementation Status

| Component | Status | Notes |
|---|---|---|
| Shared Pydantic Contracts (`backend/shared/contracts/`) | Implemented & tested | Includes Phase 1–3 typed boundaries, `SensorModality`, `SatelliteSearchRequest`, and all 9 specialist I/O contracts. |
| SQLite Persistence (`backend/services/persistence.py`, v3) | Implemented & tested | WAL mode, FK enforcement, append-only triggers, `operation_executions`, and `workflow_checkpoints`. |
| Evidence Ledger & Validator (`backend/evidence/ledger.py`, `backend/services/evidence_policy_validator.py`) | Implemented & tested | Atomic bundles, forward/backward/multi-type relationships, authenticated `HUMAN` gating, policy checks. |
| Sentinel-2 Satellite Foundation (`backend/satellite/`) | Implemented & tested | Earth Search STAC + HTTPS COG range retrieval + deterministic NDVI processing + live reproduction verified. |
| Phase 3 Nine Specialist Responsibilities & LangGraph (`backend/agents/`) | Implemented & tested | All 9 roles integrated in `langgraph.graph.StateGraph` with parallel fan-out, bounded correction, and cancellation. |
| Phase 4 Reliability & Security Supervisors (`backend/services/reliability_supervisor.py`, `security_policy_supervisor.py`) | Implemented & tested | Retries, circuit breakers, idempotency, partial success, prompt-injection defense, tool allowlists, approval binding. |
| FastAPI Backend API (`backend/api/app.py`) | Implemented & tested | Typed REST endpoints tested via `TestClient`, including Phase 5 Wellknown discovery & Sandcovery execution routes. |
| Wellknown Network Discovery (`backend/services/wellknown.py`) | Implemented & tested | HTTPS client for `wellknown.network/api/v1` (`/search`, `/resolve`, `/agents/{id}`, `/status`, `/capabilities`), endpoint hygiene, prompt-injection scan, and offline/opt-in live tests. |
| Sandcovery Remote Workload & Comparator (`backend/satellite/sandcovery_runner.py`, `remote_workload.py`) | Implemented & tested | Bounded `/files` upload/download/delete, stdlib EC2 manifest verification, local-vs-remote comparison (`EXACT_MATCH`/`NUMERICALLY_EQUIVALENT`/`MISMATCH`), approval/idempotency binding, and zero-credit mocks. |
| External Jurisdiction / Official Records Portals | Adapter interfaces only | `JurisdictionDirectoryAdapter` and `OfficialRecordsAdapter` default to explicit `MISSING`/`UNCERTAIN` when unconfigured; tested with mocks. |
| Production Identity Provider (OIDC/JWT) | Not implemented | Fails closed unless a trusted `reviewer_authenticator` callback is injected by the host/API boundary. |
| Optional LLM `LanguageReasoner` | Protocol only | Offline workflow runs deterministically without paid LLM keys; optional `LanguageReasoner` output is treated as untrusted text. |
| Frontend UI | Not implemented | `frontend/` remains an empty directory. |

## 2. Architecture & Data Flow

```mermaid
flowchart TD
    API["FastAPI Backend (backend/api/app.py)"] --> Sec["SecurityPolicySupervisor"]
    API --> State["InvestigationStateMachine (SQLite v3)"]
    API --> Orch["Agent 1: InvestigationOrchestrator (LangGraph StateGraph)"]

    Orch --> Plan["plan (AOI + Approval Gate)"]
    Plan -->|Parallel| Sat["Agent 2: SatelliteIntelligence"]
    Plan -->|Parallel| Jur["Agent 5: JurisdictionIntelligence"]

    Sat --> Chg["Agent 3: ChangeDetection (Deterministic NDVI)"]
    Jur --> Rec["Agent 6: EnvironmentalRecords (Untrusted Docs)"]

    Chg --> Alt["Agent 4: AlternativeExplanations (HYP)"]
    Rec --> Alt
    Alt --> Pub["Agent 7: PublicRecordsPreparation (Draft-Only)"]
    Pub --> Val["EvidencePolicyValidator + Agent 8: SkepticalEvidenceAuditor"]

    Val -->|Needs correction & iter < max| Corr["Bounded Correction Router"]
    Corr --> Chg
    Val -->|Accepted / Escalated| Rep["Agent 9: Report & Action Planner (17 sections)"]
    Rep --> Review["AWAITING_HUMAN_REVIEW (HumanReviewService -> COMPLETED)"]

    Orch --> Rel["ReliabilitySupervisor (Retries, Breakers, Idempotency)"]
    Sat --> Rel
    Jur --> Rel
    Rec --> Rel
    Chg --> Ledger["EvidenceLedger + AuditEventService"]
```

## 3. Nine Specialist Responsibilities (`backend/agents/`)

1. **Agent 1 — Investigation Orchestrator (`investigation_orchestrator.py`, `graph.py`):** Compiles and runs the LangGraph `StateGraph`, checks cancellation, persists SQLite checkpoints, invokes `InvestigationStateMachine.transition()` for all state changes, enforces idempotency keys, and preserves partial success.
2. **Agent 2 — Satellite Intelligence (`satellite_intelligence.py`):** Validates AOIs, queries Earth Search STAC under `ReliabilitySupervisor`, selects observation pairs, retrieves bounded COG windows, distinguishes `OPTICAL` vs `RADAR`, and persists `OBS` (or `MISSING` on failure) records.
3. **Agent 3 — Change Detection (`change_detection.py`):** Invokes `SatelliteRasterProcessor` deterministically (rejecting `RADAR` for optical NDVI), never uses an LLM for raster math, and links `CALC` records (`DERIVED_FROM` `OBS`).
4. **Agent 4 — Environmental Alternative Explanation (`environmental_alternatives.py`):** Generates competing `HYP` records (seasonal variation, agriculture, plantation harvesting, fire, etc.) with supporting/contradicting evidence IDs and explicit non-causation caveats.
5. **Agent 5 — Jurisdiction Intelligence (`jurisdiction_intelligence.py`):** Queries injected `JurisdictionDirectoryAdapter` or explicitly emits `UNCERTAIN` + `MISSING` evidence without inventing authority mandates or borrowing foreign laws.
6. **Agent 6 — Environmental Records (`environmental_records.py`):** Queries `OfficialRecordsAdapter`, screens every document through `SecurityPolicySupervisor.inspect_untrusted_document()`, compares project boundaries (`BoundaryRelation`), preserves `CONFLICT` records, and emits `MISSING` without inferring illegality or absence of approval.
7. **Agent 7 — Public Records Preparation (`public_records_preparation.py`):** Drafts human-reviewable records requests bound to a `CanonicalAction` (`requires_human_approval=True`, `submitted=False`); never auto-submits or fabricates statutory deadlines.
8. **Agent 8 — Skeptical Evidence Auditor (`skeptical_evidence_auditor.py`):** Reads raw original `EvidenceRecord`s from `EvidenceLedger`, re-checks area/percentage math, cloud/coverage quality, `CONFLICT`s, causal/legal/absence-of-approval overreach, and overconfidence, routing bounded corrections (`correction_max_iterations`) or escalating to human review.
9. **Agent 9 — Investigation Report & Action Planner (`investigation_report_planner.py`):** Produces all 17 required sections, links every material claim to resolvable `evidence_ids`, selects one of the 6 cautious conclusion categories, preserves unresolved conflicts, and blocks `is_finalizable` until validation, conflict resolution, and human review pass.

## 4. Phase 4 Reliability & Failure-Mode Register (`backend/services/reliability_supervisor.py`)

- **Retry policy (`RetryPolicy`):** Bounded exponential backoff (`base_delay_seconds * 2**(attempt-1)` capped at `max_delay_seconds`), optional jitter, `max_attempts`, `max_elapsed_seconds`, `Retry-After` enforcement (`max_retry_after_seconds`), thread-based timeout enforcement, and immediate cancellation abort. Non-retryable categories (`AUTHENTICATION`, `AUTHORIZATION`, `INVALID_INPUT`, `INVALID_OUTPUT`, `POLICY_DENIED`, `CANCELLED`, `RESOURCE_LIMIT`) never retry.
- **Circuit breakers (`CircuitBreaker`):** Per-provider `CLOSED -> OPEN -> HALF_OPEN -> CLOSED` state machine with configurable `failure_threshold` and `recovery_timeout_seconds`.
- **Idempotency (`execute_idempotent`):** Persists operation keys and request SHA-256 hashes in `operation_executions`; replays cached results on identical retry, rejects parameter conflicts, and blocks automatic retry after uncertain `TIMEOUT` (`UNKNOWN`) outcomes.
- **Verified fallback (`execute_with_verified_fallback`):** Blocks synthetic fallback (`RELIABILITY.SYNTHETIC_FALLBACK_FORBIDDEN`) unless explicitly enabled for test/synthetic runs.

| Failure Mode | Category | System Behavior |
|---|---|---|
| STAC / COG transient 5xx or 429 | `TRANSIENT` / `RATE_LIMITED` | Bounded retry respecting `Retry-After`; trips provider circuit breaker at threshold; audits `FAILURE_AND_RECOVERY`. |
| Provider 401/403 | `AUTHENTICATION` | Fails immediately without retry; audits `FAILURE_AND_RECOVERY`. |
| Operation timeout | `TIMEOUT` | Aborts attempt; idempotent operations enter `UNKNOWN` to block unsafe double execution. |
| Cancellation during retry | `CANCELLED` | Stops before next attempt and transitions investigation to `CANCELLED`. |
| Upstream satellite failure | `PROVIDER_UNAVAILABLE` | Emits `MISSING` evidence; independent jurisdiction/records branches continue (`partial_success=True`). |

## 5. Phase 4 Security & Approval Enforcement (`backend/services/security_policy_supervisor.py`)

- **Tool permissions (`DEFAULT_AGENT_TOOL_POLICIES`):** Strict per-role allowlists; `shell.exec`, `python.eval`, `fs.write_unrestricted`, `fs.read_arbitrary`, `external.submit_auto`, `state.force_complete`, and `ledger.mutate_or_delete` are unconditionally forbidden.
- **Prompt-injection defense (`inspect_untrusted_document`):** Wraps all retrieved documents, PDFs, HTML, and LLM text in `UntrustedContentEnvelope(trust_level="UNTRUSTED_DATA")`, normalizes zero-width/NFKC obfuscation and base64 substrings, scans for override/hijack/bypass/exfiltration/system-delimiter patterns, redacts secret values, and logs `SECURITY_DECISION` (`PROMPT_INJECTION_DETECTED`).
- **File & path security:** Enforces extension allowlists, `%PDF-` signature validation, request/document byte limits (including pre-parse HTTP 413 payload limit middleware), symlink blocking (`SECURITY.SYMLINK_BLOCKED`), and path-traversal rejection (`validate_safe_file_path`).
- **Approval & human review enforcement:** Approvals bind `investigation_id`, `action_id`, canonical SHA-256 `action_hash`, `decision`, `reviewer_identity`, `timestamp`, and `expires_at`. `HumanReviewService` and `ApprovalVerificationService` fail closed without a trusted `reviewer_authenticator` (`401` in API). Agents cannot authorize external submissions (`SECURITY.AGENT_EXTERNAL_SUBMISSION_DENIED`) or transition investigations to `COMPLETED`.

## 6. FastAPI Endpoints (`backend/api/app.py`)

- `POST /investigations` — create investigation (`201`)
- `GET /investigations/{investigation_id}` — get state snapshot & transition history
- `GET /investigations/{investigation_id}/progress` — get workflow progress & SQLite checkpoint
- `POST /investigations/{investigation_id}/run` — execute LangGraph workflow (supports `idempotency_key`; rejects `COMPLETED`/`FAILED` terminal states with `409` and cross-investigation actions/claims with `422`)
- `POST /investigations/{investigation_id}/cancel` — cancel investigation & halt future execution
- `GET /investigations/{investigation_id}/evidence` — query ledger records (optional `evidence_type`)
- `GET /investigations/{investigation_id}/observations` — `OBS` records
- `GET /investigations/{investigation_id}/changes` — `CALC` records
- `GET /investigations/{investigation_id}/hypotheses` — `HYP` records
- `GET /investigations/{investigation_id}/objections` — `CONFLICT` / auditor objection records
- `POST /investigations/{investigation_id}/approvals` — authenticated reviewer approval/rejection (`401` if unauthenticated, `400` if secret-bearing)
- `POST /investigations/{investigation_id}/human-review` — authenticated `HUMAN` review & optional gated `COMPLETED` transition
- `POST /investigations/{investigation_id}/wellknown/discover` — query & verify Wellknown capabilities (`OBS`/`TOOL`/`MISSING`, no auto-execution)
- `POST /investigations/{investigation_id}/sandcovery/execute` — approval-gated bounded Sandcovery file upload, execution, download & local comparison
- `GET /investigations/{investigation_id}/report` — latest structured 17-section report
- `GET /investigations/{investigation_id}/audit` — append-only audit trail
- Full Phase 5 details & commands: see [`phase5-sandcovery-wellknown.md`](./phase5-sandcovery-wellknown.md).

## 7. Environment Setup, Dependencies & Testing Instructions

- **Python:** 3.10.11 in `backend/.venv`.
- **Dependencies (`backend/requirements.txt`):** `fastapi==0.162.5`, `httpx==0.29.0`, `langgraph==1.2.25`, `numpy==2.2.6`, `pydantic==2.14.4`, `python-dotenv==1.2.4`, `rasterio==1.4.3`.
- **Environment file:** Copy `backend/.env.example` to `backend/.env` only if running optional live Sandcovery opt-in tests (`SANDCOVERY_API_KEY` is not required for Phases 1–4). Keep `.env` untracked.
- **Run all backend tests (from `backend/`):**
  ```powershell
  .\.venv\Scripts\python.exe -m unittest discover -s tests -v
  ```
- **Run compile, dependency, and diff checks:**
  ```powershell
  .\.venv\Scripts\python.exe -m compileall -q api agents evidence satellite services shared tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
