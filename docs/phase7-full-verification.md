# EarthTrace Phase 7 — Full System Verification Report

**Status:** `PASS WITH LIMITATIONS`  
**Branch:** `phase-1b/shared-contracts`

---

## 1. Automated Test Inventory

### Backend (`backend\.venv\Scripts\python.exe -m unittest discover -s tests -v`)
- **Discovered:** `179`
- **Passed:** `176`
- **Failed:** `0`
- **Errors:** `0`
- **Skipped:** `3` *(intentional opt-in external live gates; never counted as passed)*:
  1. `test_live_phase5_small_manifest_upload_exec_download_cleanup` (`test_sandcovery_phase5.SandcoveryPhase5LiveOptInTests`) — skipped (`RUN_SANDCOVERY_PHASE5_LIVE_TESTS=1` unset)
  2. `test_live_harmless_python_execution` (`test_sandcovery_runner.SandcoveryExecutionServiceTests`) — skipped (`RUN_SANDCOVERY_LIVE_TESTS=1` unset)
  3. `test_live_readonly_anonymous_search_resolve_and_status` (`test_wellknown.WellknownLiveOptInTests`) — skipped (`RUN_WELLKNOWN_LIVE_TESTS=1` unset)

### Frontend (`frontend/` Vitest + TypeScript + Next.js Production Build)
- **Typecheck (`npm run typecheck`):** Exit `0` (`tsc --noEmit`)
- **Production Build (`npm run build`):** Exit `0` (`next build` — compiled + lint/type-checked + generated all `14` static/dynamic routes)
- **Frontend Unit & Workflow Tests (`npm test`):** `2` test files (`11` tests discovered, `11` passed, `0` failed, `0` skipped)

### Code Hygiene & Dependency Checks
- `python -m compileall -q .`: Exit `0`
- `python -m pip check`: Exit `0` (`No broken requirements found.`)
- `git diff --check`: Exit `0`

---

## 2. Live Frontend-to-Backend HTTP & SQLite Verification

Executed against a live `uvicorn api.server:app` (`127.0.0.1:8011`) and live `next start` (`127.0.0.1:3011`) backed by an isolated temporary SQLite database (`EARTHTRACE_LOCAL_DEV_REVIEWERS=phase7-reviewer`):
- **All 11 Next.js App Router pages + `/investigations/{id}`:** Returned `HTTP 200` with `X-Frame-Options: DENY` and `X-Content-Type-Options: nosniff`.
- **API & Security Checks Verified Live Over HTTP:**
  - `GET /health`: `200 OK`, `database_ok=True`, `schema_version=3`, `Access-Control-Allow-Origin: http://localhost:3000`.
  - `POST /aoi/validate`: Rejected self-intersecting bowtie polygon (`valid=false`); accepted valid GeoJSON Polygon (`valid=true`).
  - `POST /investigations` -> `GET /investigations` -> `GET /investigations/{id}/progress`: Verified persisted round-trip (`count=1`).
  - Error paths: `404` on unknown investigation UUID; `401` on unauthenticated `/approvals` identity; `400` on secret-bearing parameters (`api_key`).
  - `POST /approvals` -> `GET /approvals` -> `GET /audit`: Verified `201` decision persistence and append-only audit creation.
  - SQLite verification on closed DB: `PRAGMA integrity_check = ok`, `PRAGMA foreign_key_check = 0` violations.

---

## 3. End-to-End Investigation With Live Sentinel-2 + Live Wellknown

Executed cleanly against an isolated temporary SQLite database (`data_designation=REAL`, AOI `[77.58, 12.96, 77.588, 12.968]`, dates `2024-01-01` to `2025-03-01`):
- **All 9 Specialist Graph Nodes Completed (`failed_nodes=[]`):** `plan`, `jurisdiction_intelligence`, `satellite_intelligence`, `change_detection`, `environmental_records`, `environmental_alternatives`, `public_records_preparation`, `verify_and_audit`, `report_planner`.
- **Real Sentinel-2 L2A Retrieval & NDVI Processing (`PASS`):** Retrieved `S2B_43PGQ_20240313_0_L2A` and `S2B_43PGQ_20250206_0_L2A` via Earth Search STAC + HTTPS COG range reads; computed `5.4667%` potential spectral vegetation change (`DATA_DESIGNATION=REAL`).
- **Live Wellknown Anonymous Capability Discovery (`PASS`):** Returned `3` capability recommendations with `auto_executed=False`.
- **Explicit Adapter Gaps Preserved:** Jurisdiction & Official Permit portal adapters recorded explicit `MISSING` online evidence (`Not explained by available records`), generated an unsubmitted public-records request draft (`submitted=False`), escalated via Skeptical Auditor, recorded authenticated `HUMAN` review (`NEEDS_MORE_EVIDENCE`), and persisted `20` Evidence Ledger records and `68` audit events (`final_state=AWAITING_HUMAN_REVIEW`).

---

## 4. Sandcovery Verification Status & Proposed Live Test Plan

- **Historical Logs (`backend/logs/sandcovery-executions.jsonl`):** Contains `10` entries from `2026-12-11` (`sbx_01a26617-...` through `sbx_01a2663c-...`, all destroyed cleanly). Those entries come from legacy Phase 1/2 runner tests and **do not** constitute proof of Phase 5 file transfer or local-vs-remote output comparison.
- **Current Phase 7 Action:** Zero Sandcovery sandboxes created and zero credits spent (respecting strict authorization & `FREE_ONLY` rules).
- **Offline Coverage:** `SandcoveryRemoteWorkloadService` and guarded `SandcoveryExecutionService` (`FREE_ONLY` default, `selected_slug` pinning, TOCTOU drift checks, transfer hashes, cleanup handling) are verified by `10` offline `httpx.MockTransport` test methods + legacy safety tests in `test_sandcovery_phase5.py` and `test_sandcovery_runner.py`.

### Proposed Live Sandcovery Test Plan (Awaiting Explicit Operator Authorization & Free/Paid Allowance)
1. **Cost Estimate & Capacity:** Run `SandcoveryRemoteWorkloadService.preflight_estimate()` (`POST /estimates`) for `ec2/2x4` (`ttl_seconds=120`) verifying capacity (`free` under `FREE_ONLY`, or explicit human approval ceiling under `PAID_EXPLICITLY_AUTHORIZED`).
2. **Runtime:** Confirm EC2 AL2023 Python 3.9+ stdlib execution (`ec2/2x4` pinned in `POST /sandboxes`).
3. **Approval:** Issue single-use `ApprovalContract` bound to manifest SHA-256, `selected_slug`, `ttl_seconds`, `spending_policy`, and `max_estimated_micro_usd`.
4. **Input Transfer & Integrity:** Upload `remote_manifest_workload.py` + `<= 10 KB` canonical `SYNTHETIC` `manifest.json` (`PUT /files/content`), verify size (`GET /files`) and remote SHA-256 echo.
5. **Execution & Output Retrieval:** Execute stdlib manifest verification (`POST /exec`), download `/workspace/output.json`, verify downloaded SHA-256 matches stdout digest.
6. **Comparison & Cleanup:** Verify `EXACT_MATCH` against local reference evaluation, delete files & destroy sandbox (`DELETE /sandboxes/{id}`), and inspect Evidence Ledger + audit `cleanup_status=succeeded`.

---

## 5. Deployment Readiness Summary

- **Local Dev / Demonstration Stack:** Verified (`uvicorn api.server:app` + `next start`, SQLite schema v3, CORS, security headers, `/health`, `/settings`).
- **Production Deployment Verdict:** **`BLOCKED`** — OIDC/JWT identity provider, TLS termination/reverse proxy, secret manager, encrypted-at-rest managed database backups, and cloud hosting environment are not integrated or provisioned.
