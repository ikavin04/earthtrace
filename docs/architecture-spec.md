# EarthTrace Architecture Specification

**Status:** Authoritative architecture baseline; implementation status is updated in Sections 5 and 7.

**Authority:** Original EarthTrace Master Development Specification Section 3, the user-supplied authoritative role and service catalog, the Phase 0 audit, the Phase 1A repository baseline, and the complete seven-section correction document reproduced below. If a design choice conflicts with a source requirement, the source requirement takes precedence.
**Scope:** Architecture, responsibility mapping, implementation order, and verification plan. Requirements remain authoritative whether or not implemented; code and test evidence determine implementation status.

### Status vocabulary

- **Original requirement:** stated by the Master Development Specification or the seven mandatory corrections.
- **Implemented baseline:** verified in the Phase 1A source/tests; this does not imply the complete architecture feature exists.
- **Proposed:** a module, contract shape, routing decision, or test plan introduced here to make the source requirements implementable. Proposed choices require review.
- **Planned:** required but not yet implemented.
- **Unverified:** depends on external documentation, data, runtime behavior, or test evidence not yet available.

## 1. Mandatory architecture corrections

The following requirements are mandatory and are retained from the supplied correction document.

### 1. Agent implementation strategy

The nine specialist roles are functional responsibilities, not a requirement for nine independent LLM calls.

Use:

- LangGraph for orchestration.
- LLMs only for tasks requiring language reasoning, interpretation or investigation.
- Deterministic Python services for geospatial calculations, validation, security and state transitions.
- Structured Pydantic inputs and outputs for every agent boundary.

Do not use an LLM for satellite pixel calculations, area calculations, CRS transformations or policy enforcement.

### 2. Independent evidence auditing

The Skeptical Evidence Auditor must receive:

- Original evidence records.
- Source references.
- Geospatial calculations.
- Original agent claims.
- Processing parameters.
- Known limitations.

It must not rely exclusively on agent-generated summaries.

Test it using deliberately incorrect claims and contradictory evidence.

### 3. Sandcovery workload contract

Keep the main EarthTrace application and LangGraph orchestration in the local backend or its eventual application deployment environment.

Use Sandcovery only for selected isolated workloads.

Implement a defined workload lifecycle:

1. Create workload.
2. Validate workload input.
3. Prepare and transfer required inputs using documented Sandcovery file-transfer operations, if available.
4. Verify transferred input integrity.
5. Execute workload.
6. Capture stdout, stderr and exit code.
7. Retrieve output artifacts where required.
8. Validate output integrity and schema.
9. Compare results with local execution when applicable.
10. Attempt cleanup.
11. Persist execution and cleanup records.

Before implementing file transfer, inspect the official API specification. Never invent endpoints or request formats.

Do not assume NumPy, Rasterio or any other dependency exists in the remote runtime.

Use a reproducible runtime strategy:

- Verified installed packages;
- Supported environment configuration;
- Or a compatible packaged workload.

Record dependency versions.

Never transfer credentials or unrelated local files into a sandbox.

Apply input-size, runtime and resource limits.

### 4. Shared investigation state machine

Implement explicit workflow states:

- `CREATED`
- `PLANNED`
- `AWAITING_APPROVAL`
- `EXECUTING`
- `VERIFYING`
- `AUDITING`
- `NEEDS_MORE_EVIDENCE`
- `AWAITING_HUMAN_REVIEW`
- `COMPLETED`
- `FAILED`
- `CANCELLED`

Validate every state transition.

Never allow an agent to move the investigation directly to COMPLETED without required validation and human review.

### 5. Human approval security

Approval must be enforced by the backend.

An approval must be bound to:

- Investigation ID.
- Proposed action ID.
- Action parameters or their canonical hash.
- Approval decision.
- Timestamp.
- Expiry or validity period.

If the action parameters change, previous approval must become invalid.

A rejected action must not execute.

### 6. Data provenance and reproducibility

For every real satellite workload, record:

- Source identifier.
- Acquisition dates.
- Input file hashes.
- CRS.
- Raster dimensions.
- Resolution.
- Processing library versions.
- Analysis parameters.
- Output file hashes.
- Execution environment.

Synthetic and real-data results must remain explicitly distinguishable.

### 7. Testing requirements

Add dedicated tests for:

- Sandcovery input upload and output retrieval, if supported by the documented API.
- Input and output integrity.
- Remote dependency availability.
- Sandbox timeout.
- Sandbox expiration.
- Cleanup failure.
- Duplicate workload prevention.
- Local versus remote calculation consistency.
- Stale human approval.
- Approval invalidation after action modification.
- Auditor independence.
- Invalid state transitions.

A feature is not complete merely because the corresponding code exists. Require test evidence.

Do not claim full Sandcovery integration until a real workload with its required input data has been executed, its outputs retrieved and validated, and cleanup attempted successfully.

## 2. Verified baseline and boundaries

The Phase 0 audit and current tracked repository establish the following:

- The project is currently a backend utility, not a complete application. There is no implemented API, frontend, evidence ledger, LangGraph orchestration, investigation state machine, approval workflow, or specialist agent.
- Existing source is limited to the Sandcovery runner, local raster comparison workload, Sandcovery workload launcher, and their tests. The `backend/agents`, `backend/api`, `backend/evidence`, `frontend`, `shared`, and `docs` areas have no implemented application modules (this document is the first architecture document).
- [`sandcovery_runner.py`](../backend/satellite/sandcovery_runner.py) creates a sandbox, polls status, executes a command, captures output, attempts deletion, and writes execution metadata. It has no documented file upload/download operations.
- [`change_detection_workload.py`](../backend/satellite/change_detection_workload.py) performs a deterministic, threshold-based, single-band raster comparison locally and generates synthetic inputs. Synthetic output is explicitly not satellite-domain validation.
- [`sandcovery_workload.py`](../backend/satellite/sandcovery_workload.py) embeds and runs the synthetic Python workload remotely, validates its JSON stdout, and reports sandbox metadata. It does not transfer raster input or retrieve output files.
- The runner creates a unique Sandcovery create idempotency key, but application-level duplicate-workload prevention is not present.
- Phase 1A's offline suite was previously verified as 10 tests run, 9 passed, 1 live test skipped, 0 failed. This verifies only current utilities and the live-test gate, not the architecture requirements in this document.
- `.env` files are ignored, and the backend dependency manifest currently pins `httpx==0.29.0`, `numpy==2.2.6`, `python-dotenv==1.2.4`, and `rasterio==1.4.3`.

No real satellite observation pair, acquisition metadata, workload input/output artifacts, or validated satellite change-detection result is present in the baseline.

## 3. Target architecture

The backend owns workflow control, policy enforcement, validation, and persistence. LangGraph coordinates specialist responsibilities; Sandcovery is a boundary for selected isolated computations, not the application host.

```mermaid
flowchart TD
    Client[Future client or operator]
    API[Backend API and Pydantic request/response contracts]
    Approval[Backend approval service]
    State[Investigation state machine]
    Graph[LangGraph orchestration]
    Roles[Nine specialist responsibilities]
    Deterministic[Deterministic domain services]
    Evidence[Evidence ledger and original evidence records]
    Auditor[Skeptical Evidence Auditor]
    Workload[Workload lifecycle and Sandcovery adapter]
    Sandbox[Selected isolated Sandcovery workload]
    Provenance[Provenance and execution records]

    Client --> API
    API --> Approval
    API --> State
    State --> Graph
    Graph --> Roles
    Roles --> Deterministic
    Roles --> Evidence
    Graph --> Workload
    Workload --> Sandbox
    Sandbox --> Workload
    Workload --> Provenance
    Evidence --> Auditor
    Deterministic --> Auditor
    Roles --> Auditor
    Auditor --> State
    Approval --> State
    State --> API
```

### Design rules

1. Preserve all nine specialist responsibilities and their source-of-truth definitions. They may be orchestrated as LangGraph nodes and may share model calls; their responsibilities must not be dropped, merged, or redefined by this architecture.
2. Use Pydantic contracts at API, graph-node, workload, approval, and evidence boundaries. LLM outputs are untrusted proposals, not authorization or state-transition commands.
3. Use deterministic services for geospatial calculations, input/output validation, hashes, dependency checks, state transitions, approval verification, and policy decisions.
4. Pass the Skeptical Evidence Auditor original evidence and provenance-bearing records alongside claims; never reduce its input to another agent's summary.
5. Keep workflow state and approval decisions in backend-controlled persistence. A graph node cannot bypass the state machine or approval service.
6. Invoke Sandcovery only for explicitly selected, bounded workloads. Transfer only required, validated input files and never credentials or unrelated files.
7. Persist enough execution and provenance metadata to reproduce and audit each workload. Preserve an explicit synthetic/real data label end-to-end.

## 4. Planned module and responsibility map

All paths below are proposals. They are not existing files and their presence here is not evidence that a requirement is implemented.

| Requirement area | Planned module(s) | Implementation responsibility | Planned verification |
|---|---|---|---|
| Nine specialist responsibilities and structured boundaries | `backend/agents/` and `backend/shared/models/` | Preserve all nine original roles and responsibilities as specified below; register them with LangGraph; define typed Pydantic input/output contracts. Avoid a one-call-per-role assumption. | Registry/graph test confirms all nine named responsibilities are represented; contract tests reject malformed node input/output. |
| LLM versus deterministic work | `backend/agents/graph.py`, `backend/services/`, `backend/satellite/` | LLM nodes perform language interpretation/investigation only. Deterministic service functions own pixel/area calculations, CRS transformations, validation, security and policy enforcement. | Tests compare deterministic calculations to fixed expected values and verify policy/state outcomes without model calls. |
| Independent evidence audit | `backend/agents/` (Skeptical Evidence Auditor), `backend/evidence/`, `backend/shared/models/evidence.py` | Provide original evidence records, source references, calculations, claims, parameters and limitations as distinct structured inputs; preserve links to source records. | Adversarial tests supply deliberately false claims and contradictory source evidence; assert the auditor receives source records and does not accept summaries as sole evidence. |
| Workload definition and validation | `backend/satellite/` and `backend/shared/models/workload.py` | Define workload identity, typed input/output, allowed files, size limits, runtime/resource limits, and deterministic local reference execution. | Invalid/oversized input, unsupported data, malformed output, and duplicate workload tests. |
| Sandcovery transfer contract | `backend/satellite/sandcovery_runner.py` or a separate adapter under `backend/satellite/` | Add upload/download only if supported by the official Sandcovery API specification; verify file hashes and never transfer secrets/unrelated files. | Contract tests against documented request/response schemas; upload/retrieval tests only if the official contract supports them. If unsupported, test the supported alternative and document why transfer tests do not apply. |
| Remote runtime and dependency control | `backend/satellite/` | Choose verified installed packages, supported environment configuration, or a compatible packaged workload. Record actual dependency versions. Fail clearly if required remote dependencies are unavailable. | Remote dependency-availability test; assert recorded versions; do not assume installed NumPy/Rasterio. |
| Execution and lifecycle records | Existing `backend/satellite/sandcovery_runner.py`, `backend/satellite/sandcovery_workload.py`, proposed workload persistence service | Preserve create/validate/transfer/integrity/execute/capture/retrieve/validate/compare/cleanup/record ordering. Preserve stdout, stderr, exit code, sandbox/provider/duration, and cleanup outcome. | Timeout, expiration, cleanup-failure, output-schema/integrity, local-vs-remote consistency, and lifecycle-order tests. |
| Investigation states | `backend/services/investigation_state.py`, `backend/shared/models/investigation.py` | Define the eleven required states and an explicit transition table. Only backend transition service mutates state. Gate `COMPLETED` on validation and human review. | Exhaustive permitted-transition tests plus invalid-transition and direct-to-completed rejection tests. |
| Human approval | `backend/services/approval.py`, `backend/shared/models/approval.py` | Bind approval to investigation ID, action ID, canonical parameter hash, decision, timestamp and expiry. Reject stale, changed, expired or rejected approvals before execution. | Stale approval, changed-parameter invalidation, expiry, rejected-action non-execution, and valid approval tests. |
| Evidence ledger and audit trail | `backend/evidence/ledger.py`, `backend/services/audit.py`, `backend/services/human_review.py` | Persist immutable original evidence and typed relationships; append state, validation, approval, human-review and execution audit events. Human evidence is created only through an injected authenticated-review service. | SQLite restart/transaction, relationship, append-only, secret-key redaction, human-authentication, and report-evidence-link tests. SQLite is selected for the initial local foundation; provider-specific and deployment requirements remain open. |
| Satellite provenance and reproducibility | `backend/satellite/` and `backend/shared/models/provenance.py` | For real-data runs, record source identifier, acquisition dates, input/output hashes, CRS, dimensions, resolution, library versions, parameters and execution environment. Label synthetic and real results distinctly. | Provenance completeness and hash-verification tests; synthetic/real labeling tests; reproducibility comparison test. |
| API boundary | `backend/api/` and `backend/shared/models/` | Expose typed investigation, approval, workload and evidence contracts; enforce approvals and allowed transitions server-side. | API tests verify unauthorized/rejected/stale actions cannot execute and state changes are validated. |
| Complete integration claims | `backend/tests/` and execution records | Report integration as complete only after a real workload with required inputs has run, outputs were retrieved and validated, and cleanup was attempted successfully. | Acceptance gate consumes recorded execution evidence and fails if any required lifecycle evidence is missing. Synthetic-only success cannot satisfy it. |

### Nine specialist responsibility specifications

The role names, purposes, and responsibility bullets below are **original requirements** copied from the authoritative catalog. Module paths, contract class names/fields, graph edges, LLM-vs-deterministic allocation, and concrete test names are **proposed implementation decisions**, not source-defined contracts. Every role boundary must use Pydantic input/output models. The nine roles are capabilities in the graph; they do not imply nine independent LLM calls.

#### Agent 1 — Investigation Orchestrator

- **Original purpose:** Coordinate the complete investigation workflow.
- **Original responsibilities:** Accept and validate investigation requests; create investigation state; coordinate specialist agents; execute independent tasks in parallel where appropriate; enforce dependencies; manage retries and timeouts; track workflow progress; handle agent failures; route rejected evidence for correction; request human review when required; produce final workflow status.
- **Original technical requirements:** LangGraph; typed shared state; Pydantic schemas; explicit workflow transitions; no infinite agent loops; bounded retries; explicit failure states; workflow cancellation; appropriate state persistence; no silent conversion of failed tasks into success; preserve agent outputs and evidence references.
- **Proposed module:** `backend/agents/investigation_orchestrator.py`, composed into `backend/agents/graph.py`; state transitions delegated to `backend/services/investigation_state.py`.
- **Reasoning allocation:** LLM may interpret a free-text request or summarize workflow progress when language reasoning is required. Request validation, graph routing, dependencies, limits, retries, cancellation, transitions and final status are deterministic. Orchestration cannot approve its own proposed action or bypass a supervisor.
- **Proposed Pydantic boundary:** `InvestigationRequest` → `InvestigationWorkflowResult`; shared `InvestigationState` carries investigation ID, typed request, state, task results, evidence IDs, failures, retry counts, approval references and final status. Exact field constraints are design decisions.
- **Evidence Ledger:** writes/links `TOOL` events and preserves specialist output/evidence IDs; it does not rewrite specialist evidence.
- **LangGraph dependencies/routing:** graph entry point. Starts satellite and jurisdiction discovery in parallel where independent; schedules change analysis after observations; routes environmental-record, public-records, audit and report tasks according to dependencies. Routes auditor objections to the responsible role and into `NEEDS_MORE_EVIDENCE`; routes human-gated steps to review. All loops are bounded.
- **Failure handling:** Reliability and Recovery Supervisor controls bounded retries, timeouts, partial-success recording and explicit failure/cancellation.
- **Planned tests:** request/state schema validation; bounded retry and loop termination; cancellation; dependency ordering and independent-task parallelism; failure is not converted to success; evidence references survive routing; rejected claims return to the correct role.

#### Agent 2 — Satellite Intelligence Agent

- **Original purpose:** Find and retrieve appropriate satellite observations for the investigation area.
- **Original responsibilities:** Interpret the user's area of interest; validate geographic coordinates or polygon geometry; identify available satellite data sources; find suitable acquisition dates; retrieve metadata and imagery; check resolution, cloud coverage and availability; record source identifiers and acquisition dates.
- **Original requirements:** Verify official data-access APIs; never invent endpoints; prefer free public sources; record provenance; handle missing observations and cloud contamination; distinguish radar from optical imagery; never claim an image was downloaded unless actually retrieved.
- **Potential original sources:** Copernicus Sentinel-1, Copernicus Sentinel-2, Landsat, Dynamic World, NASA FIRMS, and other legitimate public environmental datasets. These are candidates, not verified integrations.
- **Proposed module:** `backend/agents/satellite_intelligence.py`; source-specific adapters under `backend/satellite/sources/`; geometry and CRS checks delegated to the Geospatial Processing Engine.
- **Reasoning allocation:** LLM may interpret ambiguous area/date intent and explain source suitability. Geometry validation, API response validation, acquisition metadata, cloud/resolution checks, retrieval confirmation, hashes and provenance are deterministic.
- **Proposed Pydantic boundary:** `SatelliteSearchRequest` (area of interest, date window, required observation characteristics) → `SatelliteObservationSet` (source IDs, acquisition dates, sensor type, metadata, availability/retrieval state, file references, hashes, cloud/resolution fields and evidence IDs).
- **Evidence Ledger:** creates `OBS` and `TOOL` records with source URL/reference, retrieval time, observation date, exact metadata, verification status and file provenance. An unavailable or un-retrieved image is never recorded as retrieved evidence.
- **LangGraph dependencies/routing:** receives a validated investigation request from Agent 1; can run in parallel with Agent 5; supplies verified observations to Agent 3 and relevant context to Agent 4 and Agent 8.
- **Failure handling:** explicit missing-observation and source-failure results; retry/rate-limit behavior is deterministic; fallback only to verified alternate sources; preserve partial retrievals.
- **Planned tests:** valid/invalid AOI; official adapter response validation; cloud/missing-observation handling; radar/optical distinction; provenance completeness; assert no evidence says “retrieved” without a retrieved artifact; source adapter contract tests.

#### Agent 3 — Change Detection Agent

- **Original purpose:** Identify and measure potential land-cover changes; primarily invokes deterministic geospatial processing services.
- **Original responsibilities:** Compare observations from different dates; check raster alignment; validate CRS, dimensions and resolution; apply appropriate masks; calculate vegetation indicators; identify possible change areas; produce measurable outputs; record analysis parameters.
- **Potential original methods:** NDVI; NBR; land-cover classification comparison; multi-date comparison; persistence analysis; Sentinel-1 radar analysis where appropriate.
- **Original requirements:** Handle NoData and cloud masks; handle invalid denominators; handle different raster grids; record thresholds and methodology; never treat one index as definitive proof of deforestation; preserve intermediate results and metadata.
- **Proposed module:** `backend/agents/change_detection.py`; calculations delegated to `backend/services/geospatial_processing.py` (the Geospatial Processing Engine). Existing `backend/satellite/change_detection_workload.py` remains the implemented baseline calculator, not a complete change-detection agent.
- **Reasoning allocation:** LLM may explain method suitability and limits from typed results. Pixel calculations, indices, geometry/CRS transformations, alignment, masks, areas, thresholds and output validation are deterministic.
- **Proposed Pydantic boundary:** `ChangeAnalysisRequest` (observation/evidence IDs, input file references, method, parameters, masks and grid policy) → `ChangeAnalysisResult` (metrics, geometries/artifact references, intermediate outputs, CRS/grid metadata, parameters, library versions, limitations and evidence IDs).
- **Evidence Ledger:** creates `CALC` records linked to input `OBS` IDs, exact method/parameters, calculation outputs, processing versions and limitations.
- **LangGraph dependencies/routing:** depends on Agent 2's retrieved observations; sends results to Agents 4 and 8; may be re-run after corrected evidence or parameters, creating new linked evidence instead of overwriting.
- **Failure handling:** invalid grids, NoData-only coverage, invalid denominators, cloud contamination and unsupported methods become explicit errors/failure evidence, not zero-change success.
- **Planned tests:** grid/CRS mismatch; masks and NoData; denominator edge cases; deterministic index/area calculations; preservation of intermediate metadata; synthetic label; unit tests for each enabled method; graph integration from retrieved observation records to `CALC`.

#### Agent 4 — Environmental Alternative Explanation Agent

- **Original purpose:** Investigate possible explanations for detected changes.
- **Original investigation scope:** Fire; seasonal vegetation variation; agriculture; plantation harvesting; urban development; flooding; temporary vegetation loss; natural environmental disturbance; other plausible explanations.
- **Original responsibilities:** Generate competing hypotheses; identify supporting and contradicting evidence; retrieve relevant environmental context; evaluate temporal relationships; identify missing observations; explain why an alternative is plausible or weak.
- **Original requirements:** Separate observations from hypotheses; never turn speculation into fact; preserve multiple explanations; never claim nearby fire detection proves causation; never assume all vegetation loss is deforestation.
- **Proposed module:** `backend/agents/environmental_alternatives.py`; deterministic temporal/spatial queries and data validation use shared services/adapters.
- **Reasoning allocation:** LLM may compare evidence and explain competing hypotheses. Spatial/temporal overlap, dates, distances, source checks and evidence links are deterministic. Hypothesis generation is not a factual finding.
- **Proposed Pydantic boundary:** `AlternativeAnalysisRequest` (change evidence IDs, observation/time window, area and available context) → `AlternativeHypothesisSet` (multiple typed hypotheses, supporting/contradicting evidence IDs, temporal relation, confidence rationale, gaps and limitations).
- **Evidence Ledger:** records each `HYP` separately from `OBS`/`DOC`; links evidence IDs and preserves conflicts. No promotion from hypothesis to fact.
- **LangGraph dependencies/routing:** depends on Agent 3 change results and available Agent 2 observations; may consume Agent 6/verified context; returns competing explanations and gaps to Agent 8 and Agent 9.
- **Failure handling:** sparse context returns explicit uncertainty/missing evidence; unavailable sources do not eliminate an alternative.
- **Planned tests:** competing hypotheses retained; near fire does not establish causation; seasonal variation not collapsed into deforestation; source contradiction preserved; only evidence-backed temporal/spatial relations asserted; integration with auditor challenges.

#### Agent 5 — Jurisdiction Intelligence Agent

- **Original purpose:** Determine the relevant administrative and regulatory jurisdiction.
- **Original responsibilities:** Identify country and administrative area; identify potentially responsible authorities; find official jurisdiction information; identify applicable public-record systems; determine publicly accessible records; identify relevant environmental agencies.
- **Original requirements:** Prefer official sources; record source URLs and access dates; do not invent authority responsibilities; distinguish verified from inferred jurisdiction; identify jurisdictional uncertainty; do not apply one country's regulatory framework to another.
- **Proposed module:** `backend/agents/jurisdiction_intelligence.py`; deterministic geometry/administrative-boundary intersections delegated to the Geospatial Processing Engine and official-source checks to verified adapters.
- **Reasoning allocation:** LLM may interpret ambiguous agency descriptions. Geometry intersection, country/administrative lookup results, source provenance and verified/inferred classification are deterministic/explicitly sourced.
- **Proposed Pydantic boundary:** `JurisdictionRequest` (validated AOI and relevant dates) → `JurisdictionProfile` (country/admin areas, authority candidates, official source references/access dates, confidence basis and uncertainty).
- **Evidence Ledger:** creates linked `DOC`/`OBS`/`TOOL` records for official jurisdiction information; inferred jurisdiction stays labelled inferred.
- **LangGraph dependencies/routing:** can execute in parallel with Agent 2 after Agent 1 validates the request; supplies jurisdiction and official records-system candidates to Agent 6 and request-procedure context to Agent 7.
- **Failure handling:** ambiguous boundaries or missing authoritative sources return explicit uncertainty and route for review; do not borrow another jurisdiction's rules.
- **Planned tests:** boundary intersection and ambiguous AOI; official source URL/access date required; inferred versus verified state; cross-country policy contamination rejected; Agent 6/7 receive jurisdiction IDs with references.

#### Agent 6 — Environmental Records Agent

- **Original purpose:** Investigate environmental permits, approvals, project records and relevant official documents.
- **Original responsibilities:** Search official environmental databases; identify potentially relevant permits and approvals; retrieve accessible documents; extract relevant facts; identify project boundaries; compare available records with the observed area; preserve exact document references; identify missing and contradictory information.
- **Original requirements:** Prefer official government sources; preserve original documents or stable references; record publication and retrieval dates; store relevant page numbers and quotations; distinguish document claims from verified facts; never treat a missing online record as proof that no approval exists; never label activity illegal solely because a permit was not found.
- **Proposed module:** `backend/agents/environmental_records.py`; source-specific official database adapters are isolated under `backend/services/` or a future records-adapter package.
- **Reasoning allocation:** LLM may extract and summarize source text as attributed document claims. Retrieval, document hashes/references, date/page/quotation capture, geometry comparison, claim typing and missing-record state are deterministic/traceable.
- **Proposed Pydantic boundary:** `RecordsSearchRequest` (jurisdiction, AOI, dates, project/source terms) → `EnvironmentalRecordSet` (document references, source, publication/retrieval dates, page/quotation spans, project geometry, attributed claims, gaps/conflicts and evidence IDs).
- **Evidence Ledger:** stores source documents or stable original references; creates `DOC`, `MISSING` and `CONFLICT` entries without treating absence online as proof of non-existence.
- **LangGraph dependencies/routing:** depends on Agent 5's jurisdiction profile; may consume Agent 2/3 location and time details; passes verified document references and gaps to Agents 7, 8 and 9.
- **Failure handling:** unavailable database/document is recorded as a failed or partial retrieval; no negative approval/illegality inference is fabricated.
- **Planned tests:** official-source provenance and dates; page/quotation preservation; document claim versus verified fact; boundary comparison; missing online permit not treated as proof; contradiction retained; retrieval failure and partial-success integration.

#### Agent 7 — Public Records Preparation Agent

- **Original purpose:** Prepare human-reviewable requests for missing official information.
- **Original responsibilities:** Identify unavailable information; determine the relevant authority; draft focused records requests; explain why the information is needed; list specific requested documents or data; identify jurisdiction-specific procedures and limitations; provide drafts for human editing.
- **Original requirements:** Never automatically submit a request; never invent legal deadlines or statutory provisions; verify applicable request procedures; clearly identify unverified legal information; require human review and explicit approval before external submission.
- **Proposed module:** `backend/agents/public_records_preparation.py`; backend approval enforcement is in `backend/services/approval.py`.
- **Reasoning allocation:** LLM may draft and refine plain-language request text from verified gaps. Authority selection, procedure citations, uncertainty labelling, required-human-review gate and external-submit denial without approval are deterministic policy checks.
- **Proposed Pydantic boundary:** `RecordsRequestDraftInput` (missing evidence IDs, authority/jurisdiction references, verified procedure sources and requested items) → `RecordsRequestDraft` (editable text, itemized requests, cited procedure references, unverified statements and approval-required status).
- **Evidence Ledger:** links each draft to `MISSING` evidence and cited jurisdiction/procedure `DOC` records; the draft is not represented as submitted.
- **LangGraph dependencies/routing:** depends on Agents 5 and 6; may run after auditor identifies missing material. It ends in `AWAITING_HUMAN_REVIEW`; external submission requires an unchanged, current backend-bound approval and is not automated by this agent.
- **Failure handling:** absent verified procedure yields a clearly marked unverified draft or no legal procedure assertion; external action remains blocked.
- **Planned tests:** no auto-submit; missing legal source marked unverified; draft references specific missing evidence; action parameter changes invalidate approval; rejected/expired approval prevents external submission; human-editable output.

#### Agent 8 — Skeptical Evidence Auditor

- **Original purpose:** Independently challenge the investigation.
- **Original challenge scope:** Incorrect satellite interpretations; invalid geospatial calculations; poor-quality imagery; cloud contamination; incorrect temporal comparisons; weak causal explanations; unsupported permit conclusions; contradictory records; missing evidence; incorrect confidence statements; unsupported legal language; unreliable sources; claims exceeding evidence.
- **Original objection fields:** Objection ID; claim being challenged; relevant evidence IDs; reason; severity; additional evidence required; recommended correction; resolution status.
- **Original outcomes:** Accepted; rejected with evidence; needs additional evidence; escalated to human review.
- **Original requirements:** Never approve claims merely because several agents agree; preserve unresolved conflicts; route correctable problems to responsible agents; block unsupported claims from final report approval; do not invent objections merely to appear adversarial.
- **Proposed module:** `backend/agents/skeptical_evidence_auditor.py`; domain validation is independently performed by the Evidence and Policy Validator.
- **Reasoning allocation:** LLM may assess reasoning quality, alternative explanations and unsupported causal/legal language. Hashes, schemas, calculations, source links, temporal/spatial checks and policy gates are deterministic. The auditor receives raw original evidence records and references, calculations, claims, parameters and limitations—not only agent summaries.
- **Proposed Pydantic boundary:** `AuditBundle` (original evidence records and IDs, source references, calculations, claims with provenance, processing parameters, known limitations and prior objections) → `AuditResult` (typed objections, severity, evidence IDs, required evidence, correction recommendation, outcome and resolution status).
- **Evidence Ledger:** reads original records; appends `CONFLICT`/`TOOL` objection and resolution records; does not overwrite the claim or evidence it audits.
- **LangGraph dependencies/routing:** runs after relevant agents and deterministic validators have emitted evidence; routes correctable objections to responsible nodes, unresolved issues to `NEEDS_MORE_EVIDENCE` or human review, and permits Agent 9 to proceed only when required audit gates are satisfied.
- **Failure handling:** malformed auditor output is rejected by Pydantic and Security/Policy Supervisor; auditor failure cannot be interpreted as approval.
- **Planned tests:** deliberately incorrect claims; contradictory original evidence; missing source links; summary-only bundle rejected; false consensus; unsupported causal/legal language; no fabricated objection; objection routing/resolution; report blocked while unsupported claims remain.

#### Agent 9 — Investigation Report and Action Planner

- **Original purpose:** Generate a complete evidence-linked investigation report.
- **Original required report sections:** Executive summary; investigation location; investigation scope; satellite observations; acquisition dates; geospatial methodology; detected changes; alternative explanations; official records reviewed; jurisdictional findings; missing records; conflicting evidence; skeptical audit findings; evidence limitations; confidence assessment; human review requirements; recommended next actions.
- **Original requirements:** Every material factual statement links to evidence IDs. Cautious conclusion categories are: consistent with documented approval; change outside documented boundary—refer for review; not explained by available records; detection unreliable; insufficient evidence; requires field investigation. Never automatically declare a project illegal.
- **Proposed module:** `backend/agents/investigation_report_planner.py`; final claim/evidence validation delegated to the Evidence and Policy Validator.
- **Reasoning allocation:** LLM may compose narrative and organize evidence. Required sections, evidence-ID resolution, claim completeness, status labels and forbidden/unsupported assertions are checked deterministically before report release.
- **Proposed Pydantic boundary:** `ReportBuildInput` (investigation scope, verified evidence records, calculations, alternatives, jurisdiction/records findings, audit outcomes, limitations and review state) → `InvestigationReport` (all required sections, claim-to-evidence links, cautious conclusion category, confidence rationale and human review/action items).
- **Evidence Ledger:** reads evidence; report claims retain evidence IDs; final report generation is recorded as a `TOOL` audit event and does not mutate source records.
- **LangGraph dependencies/routing:** runs after required specialist results, validation and audit; may produce a draft for human review; finalization is blocked until unresolved audit objections and mandatory human review are satisfied.
- **Failure handling:** missing required inputs produce incomplete/draft status, not fabricated sections or a successful final report.
- **Planned tests:** all required sections; each material claim has resolvable evidence IDs; cautious categories only; no automatic illegality conclusion; unsupported/missing evidence blocks finalization; integration from audit resolution to report.

### Two supervisory capabilities

These are cross-cutting capabilities, not additional specialist roles or a requirement for separate LLM calls.

#### Supervisor 1 — Reliability and Recovery Supervisor

- **Original purpose/scope:** Make the complete investigation resilient. Handle satellite API timeout/authentication failure/rate limiting/invalid response/missing image; raster processing and document retrieval failures; agent timeout/malformed output; Sandcovery failure/expiration/cleanup failure; database failure; frontend/backend communication failure.
- **Original requirements:** Bounded exponential backoff; respect documented `Retry-After`; useful circuit breakers; fallback to verified alternate data sources; no unsafe fallback for legal/evidentiary claims; required idempotency; preserve failed attempts and partial success; avoid duplicate consequential actions; never fabricate results. Infrastructure recovery is deterministic; use LLM only when failure reasoning genuinely helps.
- **Proposed module/boundary:** `backend/services/reliability_supervisor.py`, invoked by graph nodes and I/O adapters through a typed `OperationContext`/`RecoveryDecision`. It controls retries, timeouts, circuit state, idempotency and partial-failure outcomes; it cannot change evidence truth or suppress errors.
- **Planned tests:** backoff bounds and documented retry timing; retry budget exhaustion; circuit open/close; idempotency prevents duplicate consequential operation; partial success and every attempt retained; cleanup failure propagated; no fabricated success; graph integration for one recoverable and one non-recoverable failure.

#### Supervisor 2 — Security and Policy Supervisor

- **Original purpose/scope:** Enforce security and human-consent policies.
- **Original requirements:** Validate external input; treat retrieved documents as untrusted; protect secrets; prevent prompt injection; restrict tool permissions; apply file/resource limits; prevent unrestricted arbitrary execution; enforce approval gates; validate approval against current action and plan; expire approval when action changes; log security decisions; prevent unauthorized external submissions. Critical security decisions are deterministic code, not prompts.
- **Proposed module/boundary:** `backend/services/security_policy_supervisor.py` around API, graph tools, Sandcovery packaging/execution, Evidence and Policy Validator, and external-action dispatch. LLM-generated intents are untrusted proposals. Only the backend validates/authorizes actions.
- **Planned tests:** prompt-injection content remains data; secret and unrelated local files excluded from sandbox bundles; arbitrary commands/tools denied outside allowlist; size/resource limits; stale/modified/rejected approval denied; unauthorized external submission prevented; security decision appended to audit trail; end-to-end hostile-document test.

### Four deterministic infrastructure services

These are required deterministic services, not LLM responsibilities. Their schemas/interfaces below are **proposed** because the original catalog does not define complete field-by-field Pydantic contracts. The Shared Evidence Ledger, Evidence and Policy Validator, and Human Review and Audit Trail have an initial SQLite-backed implementation; the Geospatial Processing Engine remains planned.

#### Service 1 — Shared Evidence Ledger

- **Original evidence types:** `OBS` satellite/sensor observation; `CALC` geospatial calculation; `DOC` document fact; `HYP` hypothesis; `MISSING` missing information; `CONFLICT` contradictory evidence; `HUMAN` human finding/decision; `TOOL` tool execution/provenance.
- **Original required fields:** unique ID; type; source; source URL or file reference; retrieval timestamp; relevant observation/publication date; exact observation, quotation or calculation; method and parameters; verification status; related evidence IDs.
- **Original rules:** no silent overwriting; preserve contradictions; no hypothesis-to-fact conversion; missing evidence cannot increase claim severity; every report claim links to evidence.
- **Module/interface:** `backend/evidence/ledger.py`, `EvidenceRecord`, typed relationship contracts, and append/read/query operations. Append is write-once from application perspective; corrections and status changes are new linked records.
- **Persistence:** SQLite file-backed storage, append-only triggers for evidence and relationships, transactional audit writes, and stable source/artifact references.
- **Verification:** offline tests cover every evidence type/required field, source/time/reference validation, restart persistence, append-only behavior, relationships, HYP/MISSING constraints, cross-investigation references, and report links. Satellite-domain evidence quality is unverified.

#### Service 2 — Geospatial Processing Engine

- **Original libraries:** NumPy, Rasterio, GeoPandas, Shapely, and other justified geospatial libraries.
- **Original responsibilities:** raster reading; CRS transformation; spatial alignment; cloud masking; NoData handling; vegetation-index calculations; change detection; area calculations; geometry validation; output generation. Calculations must be reproducible with documented parameters.
- **Proposed module/interface:** `backend/services/geospatial_processing.py`, typed `RasterAnalysisRequest`/`RasterAnalysisResult`, `GeometryValidationRequest`/`GeometryValidationResult`, and `AreaCalculationRequest`/`AreaCalculationResult`; schemas are proposals. Existing `backend/satellite/change_detection_workload.py` is a narrow baseline only.
- **Persistence/output requirement:** preserve intermediate artifacts and metadata; store input/output hashes, grids, CRS, method, parameters, library versions and environment through ledger/provenance services.
- **Planned tests:** geometry validity; CRS transformations; alignment and differing grids; cloud/NoData masks; NDVI/NBR denominator edge cases; threshold reproducibility; area calculation; intermediate outputs; local/remote calculation equality; synthetic/real labels.

#### Service 3 — Evidence and Policy Validator

- **Original checks:** schema correctness; evidence references; source provenance; timestamps; document references; geometry; CRS; numerical consistency; processing parameters; policy compliance; human approval state. Invalid claims must not silently pass into the final report.
- **Module/interface:** `backend/services/evidence_policy_validator.py`, typed `ValidationRequest`/`ValidationReport` with findings linked to claim/evidence/action IDs. All allow/deny decisions are deterministic; an LLM may not override a finding.
- **Persistence/output:** validation outcomes are linked `TOOL` evidence and audit events. Approval checks consult the backend approval registry without consuming authorization; protected dispatch still re-verifies immediately before execution.
- **Verification:** offline tests cover missing/stale references, investigation binding, CRS/numerical/parameter mismatch, synthetic-versus-real gating, missing-record policy, and blocked causal/legal claims. Full document-specific, geospatial-engine, and report-generation validation remains planned.

#### Service 4 — Human Review and Audit Trail

- **Original recorded events:** investigation creation; agent decisions; evidence creation; tool selection/execution; failure and recovery; audit objections; corrections; human approval/rejection; final report generation.
- **Original rule:** audit record must be append-only from the application's perspective.
- **Module/interface:** `backend/services/audit.py` and `backend/services/human_review.py`, typed `AuditEvent` and `HumanReviewDecision` contracts. Approval authorization remains enforced by the separate backend approval service; reviewer authentication must be injected by a trusted API/identity adapter.
- **Persistence:** SQLite append-only event history with actor/time/investigation/action/evidence references. Application service methods and database triggers reject event/evidence/transition/approval edits and deletes.
- **Verification:** offline tests cover append/query, restart persistence, secret-key redaction, immutable history, authenticated human review, state changes, approval decisions, and dispatch recovery. External identity-provider authentication is not implemented.

### Integration test suites

In addition to each role/service unit test above, the following planned graph/system tests exercise responsibility boundaries and dependencies:

1. **Investigation vertical slice:** validated request → parallel independent satellite/jurisdiction tasks → verified observation retrieval → deterministic change calculation → alternative hypotheses and official-record findings → independent audit → human-review gates → evidence-linked report. Assert all state transitions, evidence IDs and failures are persisted.
2. **Evidence adversarial slice:** inject a false claim, contradictory original records, cloud-contaminated imagery and an unsupported causal/legal statement. Auditor must receive raw evidence, generate only evidence-grounded objections, route correction, and prevent report finalization until resolved.
3. **Approval/security slice:** request external records submission; verify it only creates a draft. Reject action, alter its parameters, expire approval, and submit hostile retrieved text; assert no external action executes and security/audit decisions are recorded.
4. **Reliability slice:** simulate provider timeout/rate limit, malformed data, agent timeout, Sandcovery expiration, cleanup failure and persistence failure. Assert bounded attempts, preserved partial state, no duplicate consequential action, explicit failure status and no success-shaped fallback.
5. **Geospatial reproducibility slice:** run the same immutable input locally and remotely where supported; compare canonical outputs, verify input/output hashes, dependency versions, parameters and environment, and retain synthetic-versus-real labels.
6. **Report integrity slice:** build a report from validated evidence and audit results; assert all required sections, every material factual claim links to ledger IDs, unresolved conflict stays visible, and no automatic illegality finding is emitted.

Full Sandcovery integration remains unclaimed until a real workload with its required input data has been executed, required outputs retrieved and validated, and cleanup attempted successfully.

## 5. Implementation dependencies and order

This is the dependency order for architecture requirements. Orders 1 and 2 have an initial implementation as described below; later requirements remain pending.

The shared architecture foundation is independent of Sandcovery file-transfer verification. Investigation and agent Pydantic schemas, Evidence Ledger schemas, state-machine rules, approval contracts, and audit-event contracts may be designed and implemented before or in parallel with Sandcovery API research. Official Sandcovery documentation is a prerequisite only for implementing its file-transfer adapter or claiming remote file-transfer support.

| Order | Work package | Depends on | Exit evidence |
|---:|---|---|---|
| 0 | Reconcile the supplied original nine-role/two-supervisor/four-service catalog. | The authoritative catalog supplied for this document. | Catalog names and responsibilities are transcribed without changes (completed in this document). |
| 1 | Define shared Pydantic contracts for investigation state, every agent input/output, Evidence Ledger records, actions/approvals, audit events, workloads, provenance and execution records. | Order 0 and the Phase 1A dependency manifest. No Sandcovery API documentation is required. | Schema and validation tests pass; contracts preserve evidence references and no policy decisions are delegated to LLM output. |
| 2 | Implement the shared deterministic foundation: state machine, backend approval verifier, Evidence Ledger, evidence/policy validator, and audit-event interfaces. | Order 1. SQLite is selected and documented for the initial local foundation. No Sandcovery API documentation is required. | Initial SQLite-backed services and offline tests exist; durable approval/replay and state-history behavior is verified on local files. |
| 3 | In parallel with Orders 1–2, verify official Sandcovery API documentation for file transfer and supported runtime configuration. | Official Sandcovery API specification. Independent of shared schemas, state, approval, ledger and audit work. | Documented capabilities and exact contracts are verified, or transfer is recorded as unsupported. |
| 4 | Formalize the workload lifecycle, idempotent workload identity, resource/input limits and reproducible runtime strategy. Implement the file-transfer adapter only against the verified contract from Order 3. | Orders 1–2 for shared contracts and services; Order 3 is a prerequisite only for transfer-specific implementation or a remote-transfer support claim. | Lifecycle/failure tests cover timeout, expiration, cleanup failure, integrity, dependency availability and duplicate submission; transfer tests use only documented operations. |
| 5 | Add provenance to real satellite workload inputs and outputs while retaining explicit synthetic labeling. | Orders 1–4; a real source/data pair is required to validate acquisition provenance. | Input/output hashes and processing metadata reconcile; synthetic and real records are distinguishable. |
| 6 | Register the nine responsibilities in LangGraph and connect deterministic services and independent evidence audit. | Orders 1–5 and the catalog transcribed in this document. | Graph-level tests cover typed boundaries, auditor independence, approval/state gates, and each responsibility's retained behavior. |
| 7 | Add API integration and end-to-end workflow tests; defer any frontend until backend contracts are stable. | Orders 1–6. | End-to-end evidence demonstrates a gated investigation path; live Sandcovery claims meet the acceptance gate below. |

### Dependency inventory

- **Already pinned for existing code:** `fastapi==0.162.5`, `httpx==0.29.0`, `langgraph==1.2.25`, `numpy==2.2.6`, `pydantic==2.14.4`, `python-dotenv==1.2.4`, `rasterio==1.4.3` in [`backend/requirements.txt`](../backend/requirements.txt).
- **Selected for the initial foundation:** SQLite via Python's standard library (`schema version 3`: investigations, state transitions, evidence records/relationships, audit events, approvals, action executions, idempotent operation executions, and workflow checkpoints). No external database package was added.
- **Satellite source selection:** Earth Search by Element84 is selected for initial public STAC discovery and range-readable Sentinel-2 COG inputs. This does not select or verify a Sandcovery file-transfer strategy.
- **Remote dependencies:** current synthetic remote workload does not establish NumPy or Rasterio availability. Verify or package dependencies for each workload and record versions.

### Phase 1 persistence decision and limits

- **Choice:** SQLite is the initial persistence backend because the foundation needs local transactions, foreign keys, durable restart behavior, and append-only event/evidence storage, while Python already provides `sqlite3`. The implementation adds no dependency.
- **Default application path:** `EarthTraceFoundation` uses `backend/data/earthtrace.sqlite3`; callers can supply a path for tests or deployment. That generated database path is ignored by Git. Direct state/approval service constructors default to isolated in-memory storage unless a shared database is injected; production composition must use `EarthTraceFoundation` or inject the same file-backed `SQLiteDatabase`.
- **Transactions and concurrency:** file-backed databases use SQLite transactions, foreign-key checks, WAL mode, and a busy timeout. Optimistic state versions and unique action-execution records prevent stale updates and duplicate dispatch attempts across service instances on the same host. Multi-host/network-filesystem deployment is not supported or verified.
- **Append-only guarantees:** application operations append evidence, relationships, audit events, state transitions, and approval decisions. SQLite triggers reject update/delete operations on these records. The latest inserted reviewer decision controls whether an action remains approved, and dispatch checks it within the transaction that reserves the action. This is application-level integrity, not protection against a privileged operator replacing the database file.
- **External dispatch:** authorization is persisted as `DISPATCHING` before the callback. A crash or failure can leave an unknown outcome; restart reconciliation marks it `UNKNOWN` and replay stays blocked. This is durable at-most-once attempt protection, not exactly-once execution. Automatic retry is prohibited until an operator reconciles the external side effect.
- **Identity boundary:** approval and human-review services fail closed unless a trusted reviewer authenticator is injected. No identity provider, API authentication, or reviewer-session binding is implemented. Test authenticators are fixtures, not production authentication.
- **Secret handling:** approval parameters reject common secret-bearing field names; audit details redact values under sensitive keys; error contracts reject such keys. This cannot identify an arbitrary secret placed under a benign field name, so callers must not pass credentials or secret values into evidence, action parameters, or audit details.
- **Schema evolution and operations:** schema version 1 is the original foundation schema. Version 2 applies the required action-execution transition and reservation-retention triggers. Version 3 adds the `operation_executions` and `workflow_checkpoints` tables for idempotent reliability tracking and workflow checkpoints. Each numbered migration runs in its own SQLite transaction; a failed migration rolls back and can be retried, and databases newer than the application are rejected. No speculative future migrations are registered. Backups, retention, encryption-at-rest, and production operational recovery are not implemented.

## 6. Requirement-to-test matrix

These are planned tests, not tests already run. A requirement is not complete until its relevant test evidence exists.

| Test ID | Requirement covered | Test assertion / evidence |
|---|---|---|
| T-01 | Pydantic boundaries and nine role preservation | Every graph boundary validates typed input/output; graph registry retains all nine named original responsibilities, including their role-specific routing and evidence contracts. |
| T-02 | LLM/deterministic separation | Fixed raster/area/CRS inputs produce deterministic outputs without an LLM; approval and state decisions are deterministic backend results. |
| T-03 | Independent auditor | Auditor receives original evidence, references, calculations, original claims, parameters and limitations. Deliberately wrong claims and contradictory records are detected or explicitly challenged; summaries alone are insufficient. |
| T-04 | Documented file transfer, conditional | If the official API supports transfer, test documented upload and output retrieval schemas and verify transferred bytes. If unsupported, test the documented alternative and retain evidence of the unsupported capability; do not invent an endpoint. |
| T-05 | Input/output integrity | Altered/truncated input or output hashes are rejected; output schema and integrity must validate before results are accepted. |
| T-06 | Remote dependency availability | Workload checks required dependencies in the actual remote runtime or packaged environment, fails explicitly when unavailable, and records verified dependency versions. |
| T-07 | Sandbox timeout | Timeout is surfaced as failure, cleanup is attempted, and execution/cleanup records accurately reflect outcomes. |
| T-08 | Sandbox expiration | Expired/non-running sandbox is surfaced as a distinct failed lifecycle path; no successful result is fabricated; cleanup is still attempted where possible. |
| T-09 | Cleanup failure | Cleanup failure is recorded and surfaced while preserving the original execution result/error; it cannot be reported as successful cleanup. |
| T-10 | Duplicate workload prevention | Repeated submissions with the same logical workload identity do not execute twice; distinct inputs produce distinct identities. This is separate from the existing per-create idempotency key. |
| T-11 | Local/remote calculation consistency | For the same bounded workload and inputs, canonical local and remote outputs compare equal or report an explicit mismatch. |
| T-12 | Stale approval | Expired approval is rejected and the proposed action is not executed. |
| T-13 | Approval invalidation after modification | Any action-parameter change changes its canonical hash and invalidates the prior approval; execution is blocked pending a new decision. |
| T-14 | Rejected approval | A rejected decision cannot transition to execution; assert the workload dispatch function was not called. |
| T-15 | Invalid state transitions | Every illegal transition is rejected, including agent-originated direct transition to `COMPLETED`; completion requires validation and human-review evidence. |
| T-16 | Provenance and labels | Real-data run records every required provenance field and verifiable file hashes; synthetic output remains explicitly synthetic and cannot satisfy real-data acceptance. |
| T-17 | Full Sandcovery integration acceptance | Using real required workload input, verify execution, captured output, retrieved artifacts where required, output integrity/schema, comparison where applicable, and attempted cleanup before claiming full integration. |

## 7. Requirements not yet verified

The following are explicit gaps, not assumed capabilities:

1. **Role/service implementation status:** All nine specialist responsibilities and both supervisory capabilities (`ReliabilitySupervisor` and `SecurityPolicySupervisor`) are implemented and integrated in LangGraph (`backend/agents/`) and FastAPI (`backend/api/`), backed by SQLite schema version 3 (`backend/services/`). Deterministic geospatial processing covers Sentinel-2 L2A `NDVI_DIFFERENCE_THRESHOLD` (`backend/satellite/`); NBR, Sentinel-1 SAR, and full multi-sensor Geospatial Processing Engine extensions remain unimplemented. External LLM calls, external official jurisdiction/records portal adapters, and production identity providers use injected interfaces (offline/test suites exercise deterministic behavior and mocked adapters).
2. **Sandcovery file transfer & Phase 5 remote comparison:** Phase 5 extends `backend/satellite/sandcovery_runner.py`, adds pure-stdlib `backend/satellite/remote_manifest_workload.py`, and adds `backend/satellite/remote_workload.py` using Sandcovery's OpenAPI-verified `/files` and `/files/content` endpoints, preflight `/estimates`, bounded TTL, SHA-256 transfer verification, cleanup auditing, and local-versus-remote consistency comparison (`EXACT_MATCH` / `NUMERICALLY_EQUIVALENT` / `MISMATCH`). See [`phase5-sandcovery-wellknown.md`](./phase5-sandcovery-wellknown.md).
3. **Remote runtime (EC2 stdlib vs custom images):** Sandcovery's default `ec2` runtime ships Python 3.9 without `pip`, `numpy`, or `rasterio`, and supports only `allow_all` egress. Therefore the Phase 5 remote workload is explicitly restricted to deterministic Python standard-library manifest verification (`is_geospatial_raster_analysis=False`) rather than claiming remote Rasterio geospatial analysis.
4. **Real satellite source/data:** Earth Search STAC discovery, bounded COG retrieval, local clipped-raster processing, and Evidence Ledger provenance integration are implemented and reproduced against live Earth Search Sentinel-2 L2A data. Satellite-domain accuracy against independent ground truth remains unverified. Synthetic processor tests are labeled `SYNTHETIC` and are not satellite-domain validation.
5. **Wellknown capability discovery:** `backend/services/wellknown.py` integrates `https://wellknown.network/api/v1` (`/search`, `/resolve`, `/agents/{id}`, `/agents/{id}/status`, `/capabilities`) over HTTPS with strict endpoint validation, separated `declared`/`derived`/`observed` evidence persistence, and prompt-injection screening; discovered external agents are never auto-executed.
6. **Application persistence and API contract:** SQLite (schema v3) and FastAPI endpoints (`backend/api/app.py`) are implemented for local execution and test verification. Production identity-provider authentication (OIDC/JWT), backups, retention, encryption-at-rest, and frontend UI remain unimplemented.
7. **Architecture acceptance:** Phases 1–5 offline/adversarial/integration suites pass against deterministic and `httpx.MockTransport` adapters; live Sandcovery workload runs remain opt-in and gated behind explicit operator credit authorization (`RUN_SANDCOVERY_PHASE5_LIVE_TESTS=1` and `RUN_SANDCOVERY_APPROVE_LIVE_SPEND=1`). See [`phase5-sandcovery-wellknown.md`](./phase5-sandcovery-wellknown.md), [`backend-agents-security-api.md`](./backend-agents-security-api.md), and [`satellite-processing.md`](./satellite-processing.md).

## 8. Review status

This is the authoritative architecture specification. It preserves the original nine-role, two-supervisor and four-service catalog and all seven mandatory correction sections. The implementation status above distinguishes the completed shared deterministic foundation from planned roles, integrations, and acceptance tests; the specification itself is not evidence of implementation.
