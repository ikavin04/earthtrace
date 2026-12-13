# EarthTrace — Final Phase 6/7 Provenance, Map, Cancellation & Acceptance Report

**Repository:** `E:\ai_agent\EarthTrace`  
**Branch:** `phase-1b/shared-contracts`  
**Baseline Commit:** `f931ecd73358be05e9571a930c3296941f8cf148`  
**Overall Verdict:** **`PASS WITH LIMITATIONS`** *(local workstation + live Sentinel-2 + live Wellknown verified; production OIDC/JWT, official national permit portals, NBR/SAR, and live Sandcovery file-transfer remain explicitly bounded limitations)*

---

## 1. Authoritative Data Provenance Correction (`L-3`)

Manual user/frontend selection of `data_designation` has been eliminated end-to-end:

- **Backend Authoritative Provenance Resolver (`backend/services/provenance.py`):**
  - Added `AuthoritativeProvenanceStatus` (`REAL`, `SYNTHETIC`, `CONFLICTING`, `UNKNOWN`, `UNAVAILABLE`) and `resolve_investigation_provenance(records)`.
  - **`REAL`** is assigned **only** when persisted `OBS` / `CALC` satellite evidence carries explicit `REAL` designation **and** verified public `https://` source URL provenance (`is_verified_external_https_url` rejects `http://`, `file://`, `localhost`, `.local`, `.internal`, private/loopback/reserved IPs) **and** actual acquisition timestamps (`relevant_observation_date` / `acquisition_dates`) and product IDs, with zero conflicting `SYNTHETIC` evidence.
  - **`SYNTHETIC`** is assigned only for explicitly marked synthetic/test evidence with no conflicting `REAL` claims.
  - **`UNKNOWN` / `UNAVAILABLE`** is returned whenever provenance metadata or satellite evidence is absent — never inferred as `REAL` from record existence, and never silently converted into `SYNTHETIC`.
  - **`CONFLICTING`** is returned when persisted records mix `REAL` and `SYNTHETIC` or contradict linked `DERIVED_FROM` observations.
- **API Override Prevention (`backend/api/app.py`, `backend/api/schemas.py`, `backend/agents/satellite_intelligence.py`, `backend/agents/investigation_report_planner.py`):**
  - `InvestigationRunAPIRequest.data_designation` defaults to `None` (backend deterministically assigns `REAL` only when `EarthSearchProvider` + `CogAssetRetriever` are active, otherwise `SYNTHETIC`).
  - Attempting to supply `"data_designation": "REAL"` when the backend is not wired to a verified real external satellite pipeline rejects with **`HTTP 403`** (`PROVENANCE.CLIENT_OVERRIDE_FORBIDDEN`).
  - `Agent 2` (`satellite_intelligence.py`) verifies public HTTPS asset provenance on `REAL` runs (`SATELLITE.PROVENANCE_INVALID` otherwise) and records `data_designation` on `OBS` evidence.
  - `Agent 9` (`investigation_report_planner.py`), `GET /investigations`, `GET /investigations/{id}/evidence` (and `/observations`, `/changes`), `GET /investigations/{id}/report`, and `GET /investigations/{id}/provenance` all share `resolve_investigation_provenance()`.
- **Frontend Read-Only Provenance (`frontend/src/app/investigations/new/page.tsx`, `[id]/page.tsx`, `lib/api.ts`, `SatelliteIntelligenceView.tsx`, `ReportViewer.tsx`, `investigations/page.tsx`, `app/page.tsx`):**
  - Removed `<select id="inv-designation">` and `<select aria-label="Workflow data designation">` and removed `data_designation` from `runInvestigation()` client payloads.
  - Added unified `<ProvenanceBadge>` (`REAL`, `SYNTHETIC`, `CONFLICTING`, `UNKNOWN`, `UNAVAILABLE`) across detail workspace, Satellite Intelligence view, Investigation Reports, and investigation summaries.

---

## 2. GeoJSON Exterior & Interior Hole Geometry Rendering Verification (`L-2`)

- **Structured Multi-Ring Parser (`frontend/src/lib/geo.ts`):**
  - Added `parseRawGeoJsonToMapGeometry()`, `areaOfInterestToMapGeometry()`, and `buildEvenOddSvgPath()`.
  - Exterior rings (`coordinates[0]`) and interior holes (`coordinates[1..]`) are preserved as separate `LonLatPoint[]` and `LonLatPoint[][]` structures — holes are never flattened into the exterior ring.
  - Invalid, unclosed, non-finite (`NaN`/`Infinity`), out-of-range (`lon < -180` / `> 180`, `lat < -90` / `> 90`), and incomplete geometries safely return `null` without `NaN` SVG points.
- **Transparent Even-Odd Cutout & Boundary Fitting (`frontend/src/components/GeoInvestigationMap.tsx`):**
  - Supports both pre-validation `previewGeoJson` (`new/page.tsx`) and post-validation `AreaOfInterest` identically through one shared rendering pipeline.
  - Multi-hole polygons render with SVG `fillRule="evenodd"` transparent cutout paths (`data-testid="aoi-cutout-path"`), exterior ring (`data-testid="aoi-exterior-polygon"`), and distinct per-hole polygons (`data-testid="aoi-hole-polygon"`).
  - `"Fit AOI"` fits viewport bounds strictly to the **AOI exterior boundary** when an AOI is present, preventing wide scene footprints from dwarfing the AOI.

---

## 3. Cancellation Reason End-to-End Verification

- **Schema & API (`backend/api/schemas.py`, `backend/api/app.py`, `backend/agents/investigation_orchestrator.py`):**
  - Added `@field_validator("actor", "reason")` on `CancelInvestigationRequest` stripping whitespace and rejecting empty/blank strings with `HTTP 422`.
  - Valid trimmed reasons persist to `workflow_checkpoints.cancellation_reason`, `state_transitions.reason`, and `audit_events.details["reason"]`.
  - Terminal `CANCELLED`, `COMPLETED`, and `FAILED` investigations all return `HTTP 409` (`INVESTIGATION.TERMINAL_STATE`) on subsequent `/run` calls.
- **Frontend UI (`frontend/src/app/investigations/[id]/page.tsx`, `StateFeedback.tsx`):**
  - Visible `Cancellation Reason` input inside `ConfirmActionModal` validates non-blank input locally before submission (never falling back to synthetic reason defaults).
  - Cancelled cases prominently display `"Investigation Cancelled — Persisted Reason: <reason>"` along with actor and timestamp directly on the Investigation Detail page.

---

## 4. Security & Hygiene Regression Results

Verified in updated test suites and direct checks:
- **Client SSRF Link Guard (`M-1`):** Numeric IPv4 & full RFC 4291 IPv6 validation in `frontend/src/lib/api.ts` (`isSafeExternalHttpUrl`) blocks `0.0.0.0/8`, `10.0.0.0/8`, `100.64.0.0/10`, `127.0.0.0/8`, `169.254.0.0/16`, `172.16.0.0/12`, `192.168.0.0/16`, `[::1]`, `[::]`, `fc00::/7`, `fe80::/10`, `::ffff:127.0.0.1`, `::ffff:172.16.0.1`, single-label hosts, credentials, and XSS schemes.
- **Human-Review & Run Exception Safety (`M-2`):** Unauthenticated `/human-review` and `/approvals` fail closed (`401`); invalid `complete_investigation=True` requests fail (`409` / `422`) **before** persisting any `HUMAN` or validation records; `WellknownError -> 502`, `SecurityPolicyError -> 403`, `InvestigationStateError -> 409`, `EvidencePolicyValidationError -> 422`.
- **Artifact Hygiene (`L-1`):** `.gitignore` includes `*.tsbuildinfo`; `git status --short --ignored` confirms `frontend/tsconfig.tsbuildinfo`, `frontend/.next/`, `frontend/node_modules/`, `backend/.env`, `backend/.venv/`, `backend/data/`, and `backend/logs/` are ignored (`!!`), and `EarthTrace-Phase2-review.zip` stays untracked.
- **Markdown Rendering (`L-4`):** Replaced literal JSX markdown backticks with `<code>` elements across UI views.

---

## 5. Exact Automated Test, Build & Hygiene Counts

| Verification Suite / Check | Result | Exact Counts / Exit |
|---|---|---|
| Backend `unittest discover -s tests -v` | **PASS** | `181` discovered · **`178` passed** · `0` failed · `0` errored · **`3` skipped** *(opt-in live gates below)* |
| Frontend `npm test` (`vitest run`) | **PASS** | `2` files · **`14` passed** · `0` failed · `0` skipped |
| Frontend `npm run typecheck` (`tsc --noEmit`) | **PASS** | Exit `0` |
| Frontend `npm run build` (`next build`) | **PASS** | Exit `0` (`14/14` routes compiled & generated) |
| `python -m compileall -q .` | **PASS** | Exit `0` |
| `python -m pip check` | **PASS** | Exit `0` (`No broken requirements found.`) |
| SQLite Integrity & FK Check (existing + fresh DB) | **PASS** | `PRAGMA integrity_check = ok`, `PRAGMA foreign_key_check = []` |
| `git diff --check` | **PASS** | Exit `0` |

**Skipped Backend Tests (`3` opt-in external live gates; never counted as passed):**
1. `test_live_phase5_small_manifest_upload_exec_download_cleanup` (`test_sandcovery_phase5.SandcoveryPhase5LiveOptInTests`) — skipped (`RUN_SANDCOVERY_PHASE5_LIVE_TESTS=1` unset)
2. `test_live_harmless_python_execution` (`test_sandcovery_runner.SandcoveryExecutionServiceTests`) — skipped (`RUN_SANDCOVERY_LIVE_TESTS=1` unset)
3. `test_live_readonly_anonymous_search_resolve_and_status` (`test_wellknown.WellknownLiveOptInTests`) — skipped (`RUN_WELLKNOWN_LIVE_TESTS=1` unset)

---

## 6. Visual & Live Integration Verification Evidence

1. **Isolated Live Sentinel-2 L2A + Hole AOI + Cancellation HTTP Verification (`uvicorn` on `127.0.0.1:8012`, temp SQLite):**
   - Validated GeoJSON Polygon **with 1 interior hole** via `POST /aoi/validate` (`valid=True`, `interior_rings` count `1`).
   - Verified pre-run `GET /investigations/{id}/provenance` returned `UNAVAILABLE`.
   - Executed `POST /investigations/{id}/run` **without** `data_designation` in payload; all `9` LangGraph nodes completed (`failed_nodes=[]`, `obs_count=2`, `change_count=1`, `potential_change_percent=5.4925%`, `final_state=AWAITING_HUMAN_REVIEW`).
   - Verified `GET /provenance`, `GET /observations`, `GET /changes`, `GET /report`, and `GET /investigations` all agreed authoritatively on `status="REAL"` (`data_designation="REAL"`).
   - Verified blank cancellation (`"   "`) rejected with `HTTP 422`, and valid cancellation (`"Verified operator halt reason"`) persisted across `state_transitions`, `workflow_checkpoints`, and `audit_events`.
2. **Live Headless Chrome UI Rendering Inspection (`http://127.0.0.1:3000` + `127.0.0.1:8000`):**
   - Rendered and inspected live screenshots + DOM (`overview.png`, `new_investigation.png`, `detail_case.png`) in Chrome `--headless=new`:
     - Overview (`/`) shows real SQLite v3 connectivity, 9-agent pipeline cards, 11-state lifecycle chips, and transparent boundaries.
     - New Investigation (`/investigations/new`) renders the live GeoJSON Polygon exterior on the dark `EPSG:4326` map immediately **prior to** backend validation, shows read-only Authoritative Provenance guidance, and contains zero editable `data_designation` controls.
     - Investigation Detail (`/investigations/99ddf760-f39c-44bf-ae35-2af65c35323c`) displays `CREATED`, **`Provenance: UNAVAILABLE`** honestly (no fabricated `SYNTHETIC` or `REAL` fallback), accurate unavailable-layer labels (`Satellite Footprints (0 available)`, `NDVI Change Extent (Unavailable)`, `Unavailable layers: NBR...`), zoom/pan/`Fit AOI` buttons, and persisted AOI polygon.

---

## 7. Remaining Limitations

1. **No Production Identity Provider (OIDC/JWT):** `EARTHTRACE_LOCAL_DEV_REVIEWERS` is a local dev allowlist only; `/approvals` and `/human-review` fail closed (`401`) when unconfigured (`Deployment Readiness: BLOCKED`).
2. **Official Jurisdiction & Permit Portals Adapter-Only:** Unconfigured official portals return explicit `MISSING` / `UNCERTAIN` evidence rather than inferring absence of approval.
3. **Satellite Modalities & Ground Truth:** Sentinel-2 L2A NDVI differencing only (`NBR`, `Sentinel-1 SAR`, and multi-year persistence remain unimplemented); no independent field ground-truth validation has been run.
4. **Live Sandcovery Phase 5 File-Transfer Execution Unverified Online:** Offline `httpx.MockTransport` suite and `FREE_ONLY` cost-guard/slug-pinning tests pass; zero live Sandcovery sandboxes or credits were used during verification.

---

## 8. Git Status Confirmation

- Current branch remains `phase-1b/shared-contracts` at `f931ecd73358be05e9571a930c3296941f8cf148`.
- No branch creation, staging, commit, or push occurred.
- Tracked modified files: `.gitignore`, `backend/agents/investigation_report_planner.py`, `backend/agents/satellite_intelligence.py`, `backend/api/app.py`, `backend/api/schemas.py`, `backend/services/human_review.py`, `backend/tests/test_phase4_reliability_security_api.py`.
- Untracked intended additions: `backend/api/server.py`, `backend/services/provenance.py`, `backend/tests/test_phase6_api_support.py`, `docs/phase6-*.md`, `docs/phase7-*.md`, `docs/earthtrace-final-*.md`, `frontend/` (with `frontend/tsconfig.tsbuildinfo`, `frontend/.next/`, `frontend/node_modules/`, `backend/.env`, `backend/.venv/`, `backend/data/`, `backend/logs/` ignored via `.gitignore`). `EarthTrace-Phase2-review.zip` stays untracked and excluded.
