# EarthTrace Phase 5 — Sandcovery & Wellknown Integration

## 1. Overview & Architecture Role

Phase 5 adds two real external integrations while keeping EarthTrace's core workflow orchestration (`LangGraph`), state machine, approval enforcement, security boundaries, audit log, and Evidence Ledger deterministic and local:

1. **Wellknown (`https://wellknown.network/api/v1`):** Live AI agent / MCP server / tool discovery, capability resolution (`POST /resolve`), and independent observed availability verification (`GET /agents/{id}` and `GET /agents/{id}/status`).
2. **Sandcovery (`https://www.sandcovery.com/api/v1`):** Ephemeral isolated remote microVM provisioning, bounded workspace file upload/download/cleanup (`/files`, `/files/content`), deterministic Python 3.9+ stdlib workload execution (`/exec`), preflight cost estimation (`/estimates`), SHA-256 integrity checks, and local-versus-remote consistency comparison (`EXACT_MATCH` / `NUMERICALLY_EQUIVALENT` / `MISMATCH`).

## 2. Wellknown Integration (`backend/services/wellknown.py`)

- **Endpoints used:**
  - `GET /search` (`q`, `capability`, `protocol`, `status`, `kind`, `category`, `remote`, `claimed`, `limit`, `offset`, `sort`)
  - `POST /resolve` (`need`, `protocols`, `capabilities`, `requireLive`, `remoteOnly`, `claimedOnly`, `limit`)
  - `GET /agents/{id}` (separated `declared`, `derived`, `observed`, `verification`, `provenance` blocks)
  - `GET /agents/{id}/status` (live availability status, `lastOkAt`, `lastProbedAt`, `reliability`)
  - `GET /capabilities`
- **Security & provenance rules:**
  - **HTTPS-only & host-pinned** to `wellknown.network` (`follow_redirects=False`, private IPs / non-HTTPS / cross-host redirects rejected).
  - Bounded timeout (`10s` default) and `2 MiB` max response size (`WELLKNOWN.RESPONSE_TOO_LARGE`).
  - Anonymous read access works by default (30 req/min per IP documented); optional `WELLKNOWN_API_KEY` env var adds `Authorization: Bearer ...` and is scrubbed from error strings.
  - Discovered endpoints (`validate_discovered_endpoint`) reject `http://`, embedded credentials, `localhost`, `.local`/`.internal`, loopback, RFC1918, and link-local metadata IPs (`169.254.169.254`); `npm:` / `pypi:` local packages are separated from remote URLs.
  - All publisher/third-party summaries, descriptions, and resolution rationales are scanned through `SecurityPolicySupervisor.inspect_untrusted_document()` (`UNTRUSTED_DATA`) and never executed.
  - **No automatic execution:** Discovered external agents remain human-reviewable recommendations (`auto_executed=False`, `trust_verified=False`).

## 3. Sandcovery Integration (`backend/satellite/sandcovery_runner.py`, `remote_manifest_workload.py`, `remote_workload.py`)

- **Endpoints used:**
  - `POST /estimates`, `GET /usable-keys`
  - `POST /sandboxes` (deterministic `Idempotency-Key`), `GET /sandboxes/{id}`, `POST /sandboxes/{id}/exec`
  - `GET /sandboxes/{id}/files`, `PUT /sandboxes/{id}/files/content`, `GET /sandboxes/{id}/files/content`, `DELETE /sandboxes/{id}/files/content`
  - `DELETE /sandboxes/{id}` (always invoked in `finally`)
- **Remote workload scope & honest runtime boundaries:**
  - Default Sandcovery `ec2/2x4` sandboxes run Amazon Linux 2023 with **Python 3.9 standard library only** (no `pip`, `numpy`, or `rasterio`).
  - Phase 5 executes [remote_manifest_workload.py](file:///e:/ai_agent/EarthTrace/backend/satellite/remote_manifest_workload.py) (`STDLIB_MANIFEST_THRESHOLD_VERIFICATION`, `is_geospatial_raster_analysis=False`), validating a bounded JSON artifact manifest, computing SHA-256 digests and deterministic summary statistics, and comparing output bytes against identical local execution.
  - **Explicitly unsupported remotely on default EC2:** Remote Rasterio / NumPy GeoTIFF satellite pixel processing (requires a custom OCI image provider such as `modal` or `fly` with prebuilt geospatial binaries; `ec2` does not support custom templates).
  - **Egress limitation:** The `ec2` provider supports `egress.mode = "allow_all"` only. `WorkloadProvenance` and execution reports record this explicitly and never claim `deny_all` network isolation on EC2.
- **Security, approval, and reliability controls:**
  - Requires `ApprovalContract` bound to canonical parameters (`manifest_sha256`, `slug`, `selected_slug`, `ttl_seconds`, `max_permitted_ttl_seconds`, `spending_policy`, `max_estimated_micro_usd`, `data_designation`, `max_transfer_bytes`) via `ApprovalVerificationService.dispatch_approved_action()`.
  - Approval & preflight sequencing: `inspect_approval()` validates the signature, expiry, investigation, and parameter hash non-destructively; an initial `POST /estimates` preflight runs **before** consuming the single-use approval (`UNKNOWN` is never recorded for preflight rejections or missing estimates); and preflight is revalidated immediately before `POST /sandboxes` to catch TOCTOU estimate or runtime drift.
  - Concrete runtime pinning: When a multi-provider/wildcard slug (such as `sandcovery/2x4`) resolves to a concrete candidate (such as `ec2/2x4`), `POST /sandboxes` is always sent with `preflight.selected_slug`, never the unpinned router/wildcard slug.
  - Terminal investigation protection: Both `FastAPI` and `InvestigationOrchestrator.execute_remote_manifest_workload()` reject `CANCELLED`, `COMPLETED`, and `FAILED` investigations.
  - Remote path normalization (`validate_sandbox_file_path`) restricts all file ops strictly to `/workspace/...` and blocks `..`, `\`, and `\x00`.
  - Pre-transfer secret scanning (`assert_no_secrets`) blocks API keys/credentials from manifests or environment values.
  - Bounded `ttl_seconds` (`60..300`, default `180`, validated against `max_permitted_ttl_seconds`) and explicit transfer limits (`<= 10 MiB` default manifest cap; `< 100 MiB` Sandcovery PUT cap).
  - Cleanup status (`succeeded`/`failed`) is honestly persisted in Evidence Ledger `TOOL` records and `FAILURE_AND_RECOVERY` audit events.
  - `MISMATCH` outcomes are never silently accepted and automatically persist linked `CONFLICT` evidence.

## 4. Preflight Capacity Guard & Spending Policies

Every remote workload passes through `validate_estimate_and_enforce_policy()` (`POST /api/v1/estimates`) **before** any `POST /api/v1/sandboxes` call can occur:

- **Capacity interpretation:** Sandcovery `Estimate.capacity` reports ordered candidate payment paths:
  - `free`: Sandcovery-sponsored free vCPUh capacity (spends zero paid credits).
  - `sandcovery`: Organization credit-paid Sandcovery capacity.
  - `own`: User's own connected cloud/provider credentials (bills provider directly).
  - Hybrid spill arrays (e.g., `["free", "sandcovery"]`), missing/empty capacity arrays, unknown capacity labels, missing `ttl_micro_usd`, or mismatched runtime slugs are rejected strictly before provisioning.
- **Spending policies (`SandcoverySpendingPolicy`):**
  - `FREE_ONLY` *(default everywhere)*: Proceeds **only** when a runtime-compatible candidate explicitly advertises pure `["free"]` capacity (`COST.FREE_CAPACITY_REQUIRED` otherwise, mapped to HTTP `403`).
  - `PAID_DISABLED`: Rejects all non-free capacity (`COST.PAID_CAPACITY_DISABLED`, mapped to HTTP `403`).
  - `PAID_EXPLICITLY_AUTHORIZED`: Disabled by default on `SandcoveryRemoteWorkloadService` (`allow_paid_policies=False`). Even when enabled by the host configuration, paid execution requires a backend-authenticated `ApprovalContract` bound to `investigation_id`, `action_id`, exact `slug`, `selected_slug`, `ttl_seconds`, `spending_policy`, and positive `max_estimated_micro_usd` ceiling, deterministically prefers pure `["free"]` capacity if within ceiling or the unique lowest-cost candidate within `max_estimated_micro_usd` (rejecting conflicting/ambiguous ties), and fails (`COST.ESTIMATE_EXCEEDS_AUTHORIZED_CEILING`, HTTP `403`) if the live `POST /estimates` price drifts above `max_estimated_micro_usd`. Environment variables and UI/frontend flags alone never authorize paid spend.
- **Account allowance visibility limitations:** Standard sandbox-scoped `SANDCOVERY_API_KEY` tokens (`ak_...`) receive `HTTP 403 forbidden` on `GET /api/v1/offer`, `GET /api/v1/billing`, `GET /api/v1/keys`, and `GET /api/v1/usable-keys` (which require a `management` key or browser session). Therefore, preflight alone cannot confirm remaining monthly free vCPUh or remaining credit balance for a sandbox key.
- **Estimate vs. actual billing:** `POST /api/v1/estimates` returns a worst-case rate-card ceiling (`ttl_micro_usd`) over the full requested TTL, not guaranteed account funds and not exact post-run metered billing (actual consumption depends on provider per-second/minimum-increment billing until sandbox destruction).
- **Live verification status:**
  - **Wellknown (`wellknown.network/api/v1`):** Live read-only anonymous `/search`, `/resolve`, `/agents/{id}/status`, and `/agents/{id}` verified (`PASS`).
  - **Sandcovery (`www.sandcovery.com/api/v1`):** Preflight authentication (`200 OK` on `POST /estimates` and `GET /sandboxes`, not `POST /sandboxes`), allowance boundary visibility (`403` on `/offer`/`/billing`), and estimate payloads (`ec2/1x2` `ttl_micro_usd=1077`, `ec2/2x4` `ttl_micro_usd=2154..4307` with `capacity=["sandcovery"]`) verified live on `2026-12-12`. Live sandbox provisioning & file transfer remain **intentionally NOT RUN** under the free-allowance safety gate (`capacity` was `sandcovery`, not `free`). Full file-transfer/comparator behavior is verified offline via `httpx.MockTransport`.

## 5. API Endpoints & Demonstration Runner

- `POST /investigations/{investigation_id}/wellknown/discover` — Runs Wellknown discovery/resolution/status verification and persists `OBS`/`TOOL`/`MISSING` records (`404` missing investigation, `409` cancelled, `502` upstream error).
- `POST /investigations/{investigation_id}/sandcovery/execute` — Requires human `approval_id`; stages manifest + workload, runs preflight/TOCTOU checks, runs local vs remote comparison, cleans up sandbox, and persists `CALC`/`TOOL`/`CONFLICT` records (`403` for `COST.*`/policy denials, `409` for terminal/cancelled investigations or replay/dispatch conflicts).
- `POST /investigations/{investigation_id}/run` — Supports optional `discover_external_capabilities=True` inside the LangGraph orchestrator flow.

### Run Zero-Credit Offline Demonstration (`backend/`)
```powershell
.\.venv\Scripts\python.exe -m services.phase5_demo
```

### Run Offline Unit & Integration Tests (`backend/`)
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

### Opt-In Live Verification (`backend/`)
- **Wellknown read-only anonymous test (zero spend):**
  ```powershell
  $env:RUN_WELLKNOWN_LIVE_TESTS="1"
  .\.venv\Scripts\python.exe -m unittest tests.test_wellknown.WellknownLiveOptInTests -v
  ```
- **Sandcovery live Phase 5 test (spends free vCPUh / credits; requires explicit operator approval and `SANDCOVERY_API_KEY`):**
  ```powershell
  $env:RUN_SANDCOVERY_PHASE5_LIVE_TESTS="1"
  $env:RUN_SANDCOVERY_APPROVE_LIVE_SPEND="1"
  .\.venv\Scripts\python.exe -m unittest tests.test_sandcovery_phase5.SandcoveryPhase5LiveOptInTests -v
  ```
