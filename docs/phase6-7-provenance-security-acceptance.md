# EarthTrace — Final Provenance Security Audit and Phase 6/7 Acceptance Report

**Repository:** `E:\ai_agent\EarthTrace`  
**Branch:** `phase-1b/shared-contracts`  
**Accepted Phase 5 Baseline Commit:** `f931ecd73358be05e9571a930c3296941f8cf148`  
**Recommendation:** **`ACCEPT WITH EXPLICIT PRODUCTION LIMITATIONS`** *(authoritative multi-layer provenance verification prevents untrusted metadata or client requests from fabricating a `REAL` designation)*

---

## 1. Source Authenticity Verification Design

Previous `resolve_investigation_provenance()` logic evaluated only URL syntax safety (`is_verified_external_https_url`), a `product_id`, a timestamp, and a `data_designation == "REAL"` tag. That was replaced in `backend/services/provenance.py`, `backend/agents/satellite_intelligence.py`, and `backend/satellite/service.py` with an eight-step verification chain split across five distinct security layers plus explicit cryptographic signature accounting:

1. **Trusted Provider & Endpoint Pinning (`backend/services/provenance.py`):**
   - Pinned constants: `TRUSTED_PROVIDER_NAME = "Earth Search by Element84"`, `TRUSTED_STAC_ENDPOINT = "https://earth-search.aws.element84.com/v1/search"`, `TRUSTED_COLLECTION = "sentinel-2-l2a"`, and `TRUSTED_ASSET_HOST = "sentinel-cogs.s3.us-west-2.amazonaws.com"`.
   - `is_trusted_provider_asset_url()` rejects non-HTTPS schemes, query parameters, URL fragments, empty paths, and any host outside `TRUSTED_ASSET_HOST`.
2. **STAC Metadata Consistency (`validate_real_observation_authenticity` & `_evaluate_obs_authenticity`):**
   - Verifies the retrieved STAC `Feature` (`catalogue_item`) came from `TRUSTED_STAC_ENDPOINT`, `stac_item_id == product_id`, `stac_collection == TRUSTED_COLLECTION`, and ISO-8601 UTC `stac_datetime` equals both `provenance.relevant_observation_date` and `structured_result.acquired_at`.
   - Verifies `red` and `nir` STAC asset `href`s belong to `TRUSTED_ASSET_HOST` and match `provenance.source_url` (for the primary red band) and recorded `retrieved_assets[*].asset_href`.
3. **Actual Asset Retrieval & Content-Hash Integrity:**
   - Requires recorded `retrieved_assets` entries for at least `red` and `nir` with positive byte sizes and 64-character lowercase hexadecimal SHA-256 digests (`^[0-9a-f]{64}$`).
   - Re-hashes on-disk COG files when present (`_sha256_file`) and fails as `CONFLICTING` if file bytes disagree with recorded SHA-256 digests.
   - Verifies linked `CALC` NDVI change records reference at least two authentic `DERIVED_FROM` `OBS` records, matching `product_ids`, whose retrieved COG asset SHA-256 digests are a subset of `CALC.input_sha256`, plus a valid `output_sha256`.
4. **Enforced Pre-Persistence Execution Gates:**
   - Both `run_satellite_intelligence()` (`backend/agents/satellite_intelligence.py`) and `SatelliteExecutionService.execute()` (`backend/satellite/service.py`) run `validate_real_observation_authenticity()` before writing any `REAL` `OBS` record to SQLite (`SATELLITE.PROVENANCE_INVALID` error code on failure; `MISSING` evidence recorded honestly instead of `OBS`).
5. **No False Cryptographic Claims:**
   - `AuthoritativeProvenanceSummary.cryptographic_signature_verified` is explicitly set to `False` across all states because public Earth Search S3 COG endpoints do not supply detached cryptographic content signatures.

---

## 2. Distinction Between Security Layers

| Layer / Check | Implementation | Purpose | Sufficient for `REAL`? |
| :--- | :--- | :--- | :--- |
| **1. URL Safety Validation** | `is_verified_external_https_url()` | Blocks non-HTTPS, credentials, `.local`/`.internal`/`localhost`, private/loopback/reserved IPv4 & IPv6 SSRF targets. | **No** (arbitrary public `https://` URLs pass this layer). |
| **2. Provider Identity Validation** | `is_trusted_provider_asset_url()`, `TRUSTED_PROVIDER_NAME`, `TRUSTED_STAC_ENDPOINT`, `TRUSTED_ASSET_HOST` | Confirms declared & retrieved STAC endpoints match Earth Search Sentinel-2 L2A COG infrastructure. | **No** |
| **3. STAC Metadata Consistency** | `validate_real_observation_authenticity()`, `_evaluate_obs_authenticity()` | Enforces equality between `product_id`, `catalogue_item.id`, `collection`, acquisition timestamps, and STAC asset `href`s. | **No** |
| **4. Actual Asset Retrieval** | `CogAssetRetriever` + `retrieved_assets` checks | Proves bounded GeoTIFF band downloads occurred with recorded byte counts and timestamps. | **No** |
| **5. SHA-256 Hash Integrity Chain** | `_sha256_file()`, `CALC.input_sha256`, `CALC.output_sha256` | Binds downloaded raster bytes -> `OBS.retrieved_assets` -> `CALC.input_sha256` -> `CALC.output_sha256`. | Required together with Layers 1–4. |
| **Cryptographic Authenticity** | `cryptographic_signature_verified = False` | Explicit disclosure that no upstream HTTP/STAC digital signature is present on public Earth Search COGs. | **Not available upstream** (explicitly disclosed). |

---

## 3. Adversarial Provenance Manipulation Test Matrix

Tested in `backend/tests/test_phase6_api_support.py` (`test_provenance_adversarial_manipulation_cases` and `test_authoritative_provenance_resolution_manipulation_rejection_and_cancel_reason`):

| # | Attack / Failure Scenario | Expected Result | Observed Result |
| :---: | :--- | :--- | :--- |
| 1 | Arbitrary public HTTPS URL (`https://example.com/...`) + fabricated `product_id` | Never `REAL` (`UNKNOWN`; `url_safety_verified=True`, `provider_identity_verified=False`) | **PASS** (`UNKNOWN`) |
| 2 | Trusted provider URL + mismatched `stac_item_id` vs `product_id` | `CONFLICTING` (`metadata_consistency_verified=False`) | **PASS** (`CONFLICTING`) |
| 3 | Matching `product_id` + mismatched `stac_datetime` | `CONFLICTING` (`metadata_consistency_verified=False`) | **PASS** (`CONFLICTING`) |
| 4 | Missing acquisition timestamps (`relevant_observation_date` / `stac_datetime`) | Never `REAL` (`UNKNOWN`) | **PASS** (`UNKNOWN`) |
| 5 | Missing STAC asset references & empty `retrieved_assets` | Never `REAL` (`UNKNOWN`) | **PASS** (`UNKNOWN`) |
| 6 | Asset retrieval failure (`MISSING` record only, or `OBS` without retrieval + Agent 2 `SATELLITE.PROVENANCE_INVALID`) | `UNAVAILABLE` / `UNKNOWN`, zero spoofed `OBS` persisted | **PASS** (`UNAVAILABLE` / `UNKNOWN` / `SATELLITE.PROVENANCE_INVALID`) |
| 7 | Modified on-disk COG bytes causing SHA-256 digest mismatch | `CONFLICTING` (`sha256_integrity_verified=False`) | **PASS** (`CONFLICTING`) |
| 8 | Unrecognized provider name claiming `REAL` | `UNKNOWN` (`provider_identity_verified=False`) | **PASS** (`UNKNOWN`) |
| 9 | Conflicting metadata (e.g., `nir` STAC asset `href` pointing off `TRUSTED_ASSET_HOST` or mixed `REAL`+`SYNTHETIC`) | `CONFLICTING` | **PASS** (`CONFLICTING`) |
| 10 | Explicit `SYNTHETIC` data | `SYNTHETIC` | **PASS** (`SYNTHETIC`) |
| 11 | Legacy/incomplete `OBS` missing `stac_provenance` | `UNKNOWN` (never silently converted to `SYNTHETIC` or `REAL`) | **PASS** (`UNKNOWN`) |
| 12 | Client attempting `data_designation: "REAL"` on non-real `POST /investigations/{id}/run` | `HTTP 403` (`PROVENANCE.CLIENT_OVERRIDE_FORBIDDEN`) | **PASS** (`403`) |
| 13 | Client attempting `PATCH`/`PUT /investigations/{id}` or extra `data_designation` on `POST /investigations` | `HTTP 405` / `HTTP 422`, zero historical evidence erased | **PASS** (`405` / `422`, history intact) |

---

## 4. Live Provider & Asset Provenance Verification

Verified against the live Element84 Earth Search STAC API and public Sentinel-2 COG S3 store in an isolated temporary SQLite database (`2023-11-01` to `2024-05-01`, Kodagu AOI, dry-season window, no synthetic data):

- **STAC Endpoint:** `https://earth-search.aws.element84.com/v1/search`
- **Sample Item ID:** `S2B_43PEP_20231227_0_L2A` (`2023-12-27T05:35:37.529000+00:00`) and paired `S2B_43PEP_20240326_0_L2A` (`2024-03-26T05:35:36.530000+00:00`)
- **Asset URLs:**
  - `https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs/43/P/EP/2023/12/S2B_43PEP_20231227_0_L2A/B04.tif`
  - `https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs/43/P/EP/2024/3/S2B_43PEP_20240326_0_L2A/B04.tif`
- **Retrieved Asset Digests Recorded on `OBS`:**
  - `red`: `18991` bytes, SHA-256 prefix `e49d2c7d3651...`
  - `nir`: `20721` bytes, SHA-256 prefix `8494b376dc37...`
  - `scl`: `1333` bytes, SHA-256 prefix `8c6182c96f8a...`
- **Authoritative Summary Flags Resolved:** `status="REAL"`, `url_safety_verified=True`, `provider_identity_verified=True`, `metadata_consistency_verified=True`, `asset_retrieval_verified=True`, `sha256_integrity_verified=True`, `cryptographic_signature_verified=False`.

---

## 5. Cross-Application Provenance Consistency

Verified both in backend integration assertions (`backend/tests/test_phase6_api_support.py`) and frontend components/tests:

- **Investigation List (`GET /investigations`):** Drives Overview (`frontend/src/app/page.tsx`) and Investigations Dashboard (`frontend/src/app/investigations/page.tsx`) via shared `ProvenanceBadge`.
- **Detail Workspace & Evidence (`GET /investigations/{id}/provenance`, `/evidence`):** Renders read-only authoritative status badge with zero client override select controls.
- **Satellite Intelligence (`GET /investigations/{id}/observations`, `/changes`, `SatelliteIntelligenceView.tsx`):** Displays authoritative `ProvenanceBadge`, `Provenance Basis`, and all 5 layer flags plus `Digital Signature: None (Unsigned Public COG)`.
- **Investigation Report (`GET /investigations/{id}/report`, `ReportViewer.tsx`, `investigation_report_planner.py`):** Computes and displays identical `provenance` object and layer badges alongside `Provenance Basis`.
- Backend transition from `REAL` to `CONFLICTING` (upon appending a conflicting `SYNTHETIC` record) updates every endpoint atomically from the single source of truth `resolve_investigation_provenance()`.

---

## 6. Map, Cancellation & Full Regression Summary

### Map & Cancellation Regressions
- **Frontend (`frontend/src/__tests__/components-and-workflows.test.tsx`, `frontend/src/__tests__/api-client-and-safety.test.ts`):**
  - SSRF URL validation across IPv4 reserved/private ranges and RFC 4291 / IPv4-mapped IPv6 addresses (`4` tests): **4 passed**.
  - GeoJSON exterior + multi-hole rendering pre/post backend validation (`fillRule="evenodd"`, `aoi-cutout-path`, `aoi-hole-polygon`), `"Fit AOI"` bounding to exterior polygon, satellite footprints & change overlays when persisted, empty-state labels when absent, cancellation modal non-blank validation & persisted reason banner (`10` tests): **10 passed**.
- **Backend Cancellation End-to-End (`test_phase6_api_support.py`):**
  - Blank/whitespace reason rejected (`HTTP 422`), valid trimmed reason persisted to `workflow_checkpoints.cancellation_reason`, `state_transitions.reason`, and `audit_events.details["reason"]`, terminal states (`CANCELLED`, `COMPLETED`, `FAILED`) blocked with `HTTP 409`.

### Complete Test, Build & Hygiene Results

| Check | Exact Result |
| :--- | :--- |
| **Backend `python -m unittest discover -s tests -v`** | **182 discovered: 179 passed, 3 skipped, 0 failed, 0 errors** *(skipped: 2 Sandcovery opt-in live tests, 1 Wellknown opt-in live test)* |
| **Frontend `npm test` (`vitest run`)** | **14 passed across 2 test files, 0 failed, 0 skipped** |
| **Frontend `npm run typecheck` (`tsc --noEmit`)** | **Exit code 0** *(0 errors)* |
| **Frontend `npm run build` (`next build`)** | **Exit code 0** *(all 14 static/dynamic App Router routes built cleanly)* |
| **Python `compileall -q` (all backend packages)** | **Exit code 0** |
| **`pip check`** | **`No broken requirements found.`** |
| **SQLite `PRAGMA integrity_check` & `foreign_key_check`** | **Workspace DB: `ok []` / Fresh DB: `ok []`** |
| **`git diff --check` & `git diff --cached --check`** | **Exit code 0** *(zero whitespace errors, nothing staged)* |

---

## 7. Remaining Explicit Limitations

1. **No Cryptographic Provider Signatures:** Public Element84 Earth Search STAC/S3 COG responses do not include provider digital signatures (`cryptographic_signature_verified=False`); trust relies on pinned HTTPS endpoints, schema/timestamp/ID consistency, and local SHA-256 checks during retrieval and analysis.
2. **Authentication Scope:** Local dev mode (`EARTHTRACE_LOCAL_DEV_REVIEWERS`) or host-injected reviewer authenticator only; production OIDC/JWT identity provider is not integrated (`oidc_jwt_implemented=False`).
3. **Jurisdiction & Official Permit Portals:** Implemented via validated adapter interfaces and untrusted-data quarantining; live national permit registries are not connected.
4. **Satellite Modalities & Ground Truth:** Only Sentinel-2 L2A NDVI change detection is implemented; NBR, Sentinel-1 SAR, and independent ground-truth validation are out of scope.
5. **Opt-In Live Sandcovery & Wellknown Unit Tests:** Kept disabled (`3` skipped) by default to protect free Sandcovery credits and keep unit suites offline/deterministic.
6. **Git State:** `phase-1b/shared-contracts` at `f931ecd73358be05e9571a930c3296941f8cf148`; no commit, push, or branch creation was performed; `EarthTrace-Phase2-review.zip`, `backend/.env`, `.venv/`, `node_modules/`, `.next/`, `tsconfig.tsbuildinfo`, `data/`, and `logs/` remain unstaged/excluded.
