# EarthTrace Phase 6 — Human-Centred Frontend Implementation

**Status:** Implemented (`PASS`)  
**Framework:** Next.js `15.5.29` (App Router), React `19.0.0`, TypeScript `5.7.3` (strict mode)  
**Location:** `frontend/`

---

## 1. Architecture & Backend API Extensions

The Phase 6 frontend consumes typed FastAPI contracts without duplicating backend geospatial math, Evidence Ledger rules, state-machine validation, or approval cryptography in client code.

### Additive Backend Support (`backend/api/`)
- `GET /health` ([app.py](../backend/api/app.py)): Live SQLite connectivity, `PRAGMA user_version` (`3`), and `reviewer_authenticator_configured` status.
- `GET /settings` ([app.py](../backend/api/app.py)): Non-secret runtime configuration (`auth_mode`, `oidc_jwt_implemented: false`, `sandcovery_default_policy: FREE_ONLY`, `supported_satellite_indices: ["NDVI"]`, `unsupported_modalities: ["NBR", "Sentinel-1 SAR"]`, adapter status, CORS origins, `max_request_bytes`).
- `POST /aoi/validate` ([app.py](../backend/api/app.py)): Delegates GeoJSON/BoundingBox/Point validation to `backend/satellite/aoi.py` (`validate_geojson_polygon`, `validate_aoi`) without silent repair.
- `GET /investigations` ([app.py](../backend/api/app.py)): Returns persisted investigations ordered by `updated_at DESC` with `status` & `search` filtering and evidence/change/conflict/review summaries.
- `GET /investigations/{investigation_id}/approvals` ([app.py](../backend/api/app.py)): Returns persisted `ApprovalContract` records joined with `action_executions` status plus undecided `proposed_action` proposals extracted from `TOOL` records (e.g., Public Records drafts).
- `GET /sandcovery/executions` ([app.py](../backend/api/app.py)): Read-only inspection of `backend/logs/sandcovery-executions.jsonl` with explicit disclaimer distinguishing legacy runner logs from Phase 5 file-transfer verification.
- `backend/api/server.py`: ASGI `uvicorn` entrypoint (`create_default_app()`) enabling CORS (`http://localhost:3000`, `http://127.0.0.1:3000`), response security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Cache-Control: no-store`), and fail-closed `reviewer_authenticator` (`None` unless `EARTHTRACE_LOCAL_DEV_REVIEWERS` is explicitly configured).

---

## 2. Navigation & Implemented Pages

All 11 required navigation routes and the investigation deep-dive route are implemented with consistent loading skeletons, empty states, error banners, error boundary, and responsive desktop/mobile drawer navigation (`frontend/src/components/AppShell.tsx`):

| Nav Route | Component / Page | Primary Capabilities |
|---|---|---|
| `/` | `src/app/page.tsx` | Platform overview, 11-state lifecycle distribution, system boundary status, recent investigations. |
| `/investigations` | `src/app/investigations/page.tsx` | Search/filter across all 11 states (`CREATED`..`CANCELLED`), AOI type, timestamps, evidence counts, change %, review status. |
| `/investigations/new` | `src/app/investigations/new/page.tsx` | Scope/metadata form, GeoJSON / BoundingBox / interactive map drawing, mandatory backend `POST /aoi/validate` gate before creation. |
| `/investigations/[id]` | `src/app/investigations/[id]/page.tsx` | Unified detail view with workflow run, confirmed cancellation, and embedded Map/Satellite/Evidence/Agents/Auditor/Reviews/Report/Audit tabs. |
| `/satellite` | `src/app/satellite/page.tsx` | Sentinel-2 observation metadata, scene cloud vs. AOI valid-pixel coverage distinction, SHA-256 hashes, `REAL`/`SYNTHETIC` tags, unavailable `NBR`/`SAR` banner. |
| `/evidence` | `src/app/evidence/page.tsx` | 8-type Evidence Ledger browser (`OBS`..`TOOL`), verification filters, safe plain-text rendering, method/params, clickable relationship edges (`DERIVED_FROM`, `CONTRADICTS`, etc.). |
| `/agents` | `src/app/agents/page.tsx` | 9 specialist roles checkpoint & event view, Wellknown capability discovery (`auto_executed=False`), Sandcovery `FREE_ONLY` visibility. |
| `/auditor` | `src/app/auditor/page.tsx` | Skeptical Auditor objections, severity (`BLOCKER`/`WARNING`), challenged claims, missing evidence, non-dismissible UI. |
| `/reviews` | `src/app/reviews/page.tsx` | Pending proposed actions, canonical parameter & SHA-256 hash display, `Approve`/`Reject` confirmation modals, authenticated Human Review submission. |
| `/reports` | `src/app/reports/page.tsx` | 17-section report viewer, cautious conclusion banner, evidence-linked claim pills, blocking reasons, safe JSON export. |
| `/audit` | `src/app/audit/page.tsx` | Read-only append-only audit history with event-type and actor filters. |
| `/settings` | `src/app/settings/page.tsx` | Live `/health`, `/settings`, auth mode (`OIDC/JWT Not Implemented`), unsupported modalities, and `/sandcovery/executions` logs. |

---

## 3. Geospatial Map Attribution & Security Controls

- **Keyless Interactive Map (`GeoInvestigationMap.tsx`):** Deterministic SVG `EPSG:4326` vector canvas supporting pan, zoom, fit-to-AOI, hover coordinate readout, polygon vertex drawing, exterior + interior hole rings, STAC observation footprints with dates, and persisted NDVI change extent — zero external paid tile keys required.
- **UI Security:**
  - Zero `dangerouslySetInnerHTML`; untrusted external retrieved documents and agent metadata render strictly via escaped React text nodes.
  - `isSafeExternalHttpUrl()` parses IPv4 numerically and expands IPv6 (including bracketed `[::1]` and IPv4-mapped `::ffff:*`) to block `javascript:`, `data:`, `file:`, embedded credentials, malformed URLs, `localhost`, `.local`/`.internal`/`.arpa`, single-label hosts, `0.0.0.0/8`, `10.0.0.0/8`, `100.64.0.0/10`, `127.0.0.0/8`, `169.254.0.0/16`, `172.16.0.0/12`, `192.168.0.0/16`, multicast/reserved IPv4, and IPv6 loopback/unspecified/ULA/link-local addresses.
  - No frontend boolean or client check is used as authorization; all approvals, state transitions, and HUMAN evidence writes fail closed on the backend (`401`/`403`/`409`).
