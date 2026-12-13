# EarthTrace — Independent Phase 6 & Phase 7 Pre-Commit Acceptance Review

**Repository:** `E:\ai_agent\EarthTrace`  
**Branch:** `phase-1b/shared-contracts`  
**Baseline HEAD:** `f931ecd73358be05e9571a930c3296941f8cf148`  
**Review Mode:** Read-only code, security, integration, Git, and live verification inspection (no source edits, no staging, no commit, no push, zero Sandcovery live credits consumed)  
**Pre-Commit Verdict:** **`PASS WITH MINOR FIXES RECOMMENDED`** (`0` BLOCKER · `0` HIGH · `2` MEDIUM · `4` LOW · `1` INFORMATIONAL)

---

## 1. Git & Artifact Hygiene Inspection

Verified via `git branch --show-current`, `git rev-parse HEAD`, `git status --short --ignored`, `git diff --stat`, `git diff --cached --stat`, and `git ls-files --others --exclude-standard`:

- **Branch / HEAD:** On `phase-1b/shared-contracts` at `f931ecd73358be05e9571a930c3296941f8cf148`.
- **Staged Index:** Clean / empty (`git diff --cached --stat` returned no staged entries).
- **Modified Tracked Files (`2`):**
  - `backend/api/app.py` (`+393 / -2`)
  - `backend/api/schemas.py` (`+124`)
- **Untracked Intended Phase 6/7 Files:**
  - Backend: `backend/api/server.py`, `backend/tests/test_phase6_api_support.py`
  - Documentation: `docs/phase6-frontend-implementation.md`, `docs/phase7-full-verification.md`, `docs/earthtrace-final-known-limitations.md`, `docs/earthtrace-final-acceptance-report.md`, `docs/phase6-7-independent-review.md`
  - Frontend: `frontend/package.json`, `frontend/package-lock.json`, `frontend/next.config.mjs`, `frontend/next-env.d.ts`, `frontend/tsconfig.json`, `frontend/vitest.config.ts`, `frontend/vitest.setup.ts`, `frontend/.env.example`, and source/test files under `frontend/src/`
- **Verified Ignored Paths (`!!`):** `backend/.env`, `backend/.venv/`, `backend/data/`, `backend/logs/`, `frontend/.next/`, `frontend/node_modules/`, and `__pycache__/`.
- **Excluded Archive:** `EarthTrace-Phase2-review.zip` remains untracked and **must stay excluded** from staging and commits.
- **Defect Found (`LOW`):** `frontend/tsconfig.tsbuildinfo` appears in `git ls-files --others --exclude-standard` because `frontend/tsconfig.json` enables `"incremental": true` and `.gitignore` omits `*.tsbuildinfo`.

---

## 2. Independent Test & Hygiene Rerun Results

All commands were executed independently against the exact current working tree; skipped opt-in live tests are never counted as passed.

| Check / Suite | Exact Command | Discovered | Passed | Failed | Errored | Skipped | Exit |
|---|---|---:|---:|---:|---:|---:|---:|
| Backend Unit & Integration Suite | `backend\.venv\Scripts\python.exe -m unittest discover -s tests -v` | 179 | 176 | 0 | 0 | 3 | 0 |
| Frontend Unit & Workflow Suite | `npm test` (`vitest run` in `frontend/`) | 11 (2 files) | 11 | 0 | 0 | 0 | 0 |
| Frontend TypeScript Check | `npm run typecheck` (`tsc --noEmit`) | — | — | — | — | — | 0 |
| Next.js Production Build | `npm run build` (`next build`, 14 routes) | — | — | — | — | — | 0 |
| Python Bytecode Compilation | `backend\.venv\Scripts\python.exe -m compileall -q .` | — | — | — | — | — | 0 |
| Python Dependency Integrity | `backend\.venv\Scripts\python.exe -m pip check` | — | — | — | — | — | 0 |
| Git Whitespace Check | `git diff --check` | — | — | — | — | — | 0 |

**Skipped Backend Tests (`3` opt-in external live gates, deliberately skipped because live env flags are unset):**
1. `test_live_phase5_small_manifest_upload_exec_download_cleanup` (`test_sandcovery_phase5.SandcoveryPhase5LiveOptInTests`) — skipped (`RUN_SANDCOVERY_PHASE5_LIVE_TESTS=1` unset)
2. `test_live_harmless_python_execution` (`test_sandcovery_runner.SandcoveryExecutionServiceTests`) — skipped (`RUN_SANDCOVERY_LIVE_TESTS=1` unset)
3. `test_live_readonly_anonymous_search_resolve_and_status` (`test_wellknown.WellknownLiveOptInTests`) — skipped (`RUN_WELLKNOWN_LIVE_TESTS=1` unset)

---

## 3. Findings (Classified by Severity)

### BLOCKER
None (`0`).

### HIGH
None (`0`).

### MEDIUM

#### M-1. Client-Side External URL SSRF Filter Misses Bracketed IPv6 Loopback and `172.16.0.0/12` Private Space
- **Location:** `frontend/src/lib/api.ts` (`isSafeExternalHttpUrl`, lines 50–79) vs documentation claim in `docs/phase6-frontend-implementation.md` (line 50).
- **Evidence:**
  - `isSafeExternalHttpUrl()` checks `host === "localhost"`, `host.endsWith(".local")`, `host.endsWith(".internal")`, `host === "127.0.0.1"`, `host === "::1"`, `host.startsWith("10.")`, `host.startsWith("192.168.")`, and `host.startsWith("169.254.")`.
  - Standard WHATWG `new URL("http://[::1]:8000").hostname` returns `"[::1]"` (with brackets), so `host === "::1"` never matches bracketed IPv6 loopback (`[::1]`), `[::ffff:127.0.0.1]`, ULA (`fc00::/7`), or IPv6 link-local (`fe80::/10`).
  - It also omits RFC1918 `172.16.0.0/12` (`172.16.x.x`–`172.31.x.x`), `127.0.0.0/8` addresses beyond `127.0.0.1`, `0.0.0.0`, and CGNAT `100.64.0.0/10`, contrary to `docs/phase6-frontend-implementation.md` line 50 (*"private RFC1918/link-local IPs"*).
- **Impact:** External URLs retrieved from untrusted sources targeting `http://[::1]:8000` or `http://172.16.0.1` render as clickable links in `<SafeExternalLink>` instead of being blocked. (XSS schemes `javascript:`, `data:`, and `file:` remain blocked cleanly.)
- **Recommended Correction:** Strip `[` / `]` on IPv6 hostnames and explicitly block `0.0.0.0`, `127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `100.64.0.0/10`, `::1`, `::ffff:*`, `fc`/`fd`, and `fe80::/10`, with Vitest assertions added in `frontend/src/__tests__/api-client-and-safety.test.ts`.

#### M-2. Backend Exception Handling and Pre-Completion Guard Gaps on `/run` and `/human-review`
- **Location:** `backend/api/app.py` (`run_investigation`, lines 451–496; `submit_human_review`, lines 765–811).
- **Evidence:**
  1. `run_investigation()` explicitly returns `409 INVESTIGATION.TERMINAL_STATE` only for `{COMPLETED, FAILED}`, omitting `InvestigationStatus.CANCELLED` (unlike `execute_sandcovery_workload` at lines 858–869). Additionally, lines 491–495 catch only `ValueError` and `ReliabilityError`; if `discover_external_capabilities=True` fails with `WellknownError`, or another guardrail raises `SecurityPolicyError` / `InvestigationStateError`, FastAPI would return an unhandled `HTTP 500` instead of `502` / `403` / `409`.
  2. `submit_human_review()` calls `foundation.human_review.record_decision(decision)` at line 765 (persisting `HUMAN` evidence) *before* validating whether `body.complete_investigation=True` is valid (state == `AWAITING_HUMAN_REVIEW`, `body.decision == APPROVED`), and does not catch `EvidencePolicyValidationError` from `foundation.validate()` at line 770. If completion fails validation or state transition (`409`), the `HUMAN` record was already committed before returning the error response.
- **Impact:** Unmapped exception types under edge inputs produce `HTTP 500` instead of structured `4xx`/`502` JSON errors, and invalid `complete_investigation=True` payloads can persist `HUMAN` evidence prior to rejecting the completion request.
- **Recommended Correction:** Include `InvestigationStatus.CANCELLED` in `run_investigation`'s `409` guard and map `WellknownError -> 502`, `SecurityPolicyError -> 403`, and `InvestigationStateError -> 409`. In `submit_human_review()`, validate completion eligibility before recording `HUMAN` evidence when `complete_investigation=True` and catch `EvidencePolicyValidationError`.

---

### LOW

#### L-1. Unignored Incremental Build Artifact (`frontend/tsconfig.tsbuildinfo`)
- **Location:** `.gitignore`, `frontend/tsconfig.json` (line 15), and untracked `frontend/tsconfig.tsbuildinfo`.
- **Evidence:** `tsc --noEmit` creates `frontend/tsconfig.tsbuildinfo`, which appears in `git ls-files --others --exclude-standard`.
- **Impact:** Staging `frontend/` recursively without exclusions would commit generated cache data.
- **Recommended Correction:** Add `*.tsbuildinfo` to `.gitignore` and remove/exclude `frontend/tsconfig.tsbuildinfo` from staging.

#### L-2. GeoJSON Polygon Preview Not Rendered Before Backend Validation on New Investigation Page
- **Location:** `frontend/src/app/investigations/new/page.tsx` (`livePreviewAoi`, lines 81–116) and `frontend/src/lib/geo.ts` (`aoiToExteriorPoints`, lines 29–34).
- **Evidence:** When `aoiMode === "geojson"`, `livePreviewAoi` assigns GeoJSON `parsed.coordinates` (`number[][][]`) directly into `AreaOfInterest.coordinates`, while `aoiToExteriorPoints()` expects flat `[lon1, lat1, lon2, lat2, ...]`. Consequently `aoiRing` is `[]` until the user clicks `Validate Geometry via Backend`.
- **Impact:** Visual preview does not draw raw GeoJSON polygons prior to backend validation (backend validation and submit blocking remain intact).
- **Recommended Correction:** Flatten GeoJSON `Polygon.coordinates[0]` (and interior rings) into `[lon, lat, ...]` pairs inside `livePreviewAoi`.

#### L-3. Hardcoded `SYNTHETIC` Designation and Hidden Cancel Reason Input in Investigation Detail Page
- **Location:** `frontend/src/app/investigations/[id]/page.tsx` (lines 83–91 and 241–245).
- **Evidence:** `handleRunWorkflow()` sends `data_designation: "SYNTHETIC"` without a UI toggle for `REAL`, and `<input value={cancelReason} ... />` is rendered inside `<div style={{ display: "none" }}>`.
- **Impact:** Fails safe toward `SYNTHETIC` (cannot accidentally trigger `REAL` STAC retrieval from the detail header), though operators must start a `REAL` run from `/investigations/new` or API, and cancellation always records `"Stopped by human investigator"`.
- **Recommended Correction:** Optionally expose a `SYNTHETIC`/`REAL` selector on the detail run action and move the reason field into `ConfirmActionModal` if custom reasons are desired.

#### L-4. Raw Markdown Backticks Rendered Literally in JSX Text
- **Location:** `frontend/src/app/page.tsx`, `frontend/src/app/investigations/new/page.tsx`, `frontend/src/app/settings/page.tsx`, `frontend/src/components/HumanReviewConsole.tsx`, `frontend/src/components/EvidenceLedgerView.tsx`, `frontend/src/components/SatelliteIntelligenceView.tsx`, `frontend/src/components/AgentActivityView.tsx`.
- **Evidence:** Literals such as ``(`HTTP 401`)``, ``(`schema v3`)``, and ``(`NDVI_DIFFERENCE_THRESHOLD`)`` appear verbatim in DOM text rather than styled `<code>` elements.
- **Impact:** Minor visual polish only; zero functional or security impact.

---

### INFORMATIONAL

#### I-1. Non-Production Local-Dev Allowlist Auth & Open Development Routes
- **Location:** `backend/api/server.py` (lines 19–27), `backend/api/app.py` (lines 399–513, 813–913).
- **Evidence:** `EARTHTRACE_LOCAL_DEV_REVIEWERS` checks the JSON field `reviewer_identity` against an allowlist rather than cryptographic OIDC/JWT bearer verification, while `/investigations`, `/run`, `/cancel`, `/wellknown/discover`, and `/sandcovery/execute` carry no caller auth middleware. When unset, `/approvals` and `/human-review` fail closed (`401`). `GET /settings` accurately reports `oidc_jwt_implemented: false`.
- **Impact:** Acceptable for single-operator localhost verification; remains an explicit deployment blocker for shared/internet hosting.

---

## 4. Security & Integration Verification Summary

- **HUMAN Evidence & Approval Integrity:** Verified in `backend/services/human_review.py`, `backend/services/approval.py`, and `backend/api/app.py`. Public `append()` / `append_bundle()` reject `HUMAN` records; reviewer endpoints fail closed (`401`) when unconfigured; approvals remain SHA-256 bound to `investigation_id`, `action_id`, `action_type`, canonical parameters, and expiry; `POST /sandcovery/execute` enforces `require_human_approval=True` and `FREE_ONLY` defaults.
- **API Hardening:** `enforce_request_size_limit` rejects oversized `Content-Length` or body payloads (`413`), `_check_payload()` enforces `validate_request_size` + `assert_no_secrets` (`400`), CORS defaults strictly to `http://localhost:3000` & `http://127.0.0.1:3000`, and responses set `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, and `Cache-Control: no-store`.
- **Frontend Fidelity & Safety:** All 11 nav links and `/investigations/[id]` render real backend schemas from `frontend/src/lib/api.ts`; zero `dangerouslySetInnerHTML` usage; `<script>` payloads render safely as text; AOI creation remains gated by `POST /aoi/validate`; audit history and auditor objections are strictly read-only; no fake dashboard metrics or NDVI-as-deforestation claims appear.

---

## 5. Consolidated Correction Plan (Before or Immediately Following Commit)

1. **`frontend/src/lib/api.ts` + `frontend/src/__tests__/api-client-and-safety.test.ts` (M-1):** Update `isSafeExternalHttpUrl()` to normalize bracketed IPv6 hostnames and reject RFC1918 `172.16.0.0/12`, `127.0.0.0/8`, `0.0.0.0`, `100.64.0.0/10`, `[::1]`, `[::ffff:*]`, `fc00::/7`, and `fe80::/10`; add unit assertions for `http://[::1]:8000` and `http://172.16.0.1`.
2. **`backend/api/app.py` + `backend/tests/test_phase6_api_support.py` (M-2):** Add `InvestigationStatus.CANCELLED` to the `run_investigation` `409` check and map `WellknownError -> 502`, `SecurityPolicyError -> 403`, and `InvestigationStateError -> 409`; pre-check `complete_investigation=True` eligibility in `submit_human_review` and catch `EvidencePolicyValidationError`; add regression tests covering both paths.
3. **`.gitignore` (L-1):** Append `*.tsbuildinfo` so `frontend/tsconfig.tsbuildinfo` stays untracked and excluded.
4. **`frontend/src/app/investigations/new/page.tsx` (L-2, optional low):** Flatten GeoJSON polygon outer ring pairs inside `livePreviewAoi` so polygons preview before clicking validation.

---

## 6. Commit Readiness Recommendation

- **Recommendation:** Apply corrections **1–3** above (small, targeted patches covering M-1, M-2, and `.gitignore`) and re-run `npm test` + `unittest` before staging/committing. If you elect to commit the Phase 6/7 baseline as-is first, explicitly stage only intended files (never `git add frontend/` blindly while `frontend/tsconfig.tsbuildinfo` exists unignored, and always exclude `EarthTrace-Phase2-review.zip`, `backend/.env`, `backend/.venv/`, `backend/data/`, `backend/logs/`, `frontend/.next/`, and `frontend/node_modules/`).
- **Live Server Status Check:** Zero files were modified outside creating this review document, no staging/commit/push occurred, and zero Sandcovery credits were consumed.
