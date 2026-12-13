import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const pushMock = vi.fn();
vi.mock("next/navigation", () => ({
  usePathname: () => "/investigations",
  useRouter: () => ({ push: pushMock, replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

import { AppShell, MAIN_NAV_ITEMS } from "@/components/AppShell";
import { AuditorFindingsView } from "@/components/AuditorFindingsView";
import { AuditHistoryView } from "@/components/AuditHistoryView";
import { EvidenceLedgerView } from "@/components/EvidenceLedgerView";
import { GeoInvestigationMap } from "@/components/GeoInvestigationMap";
import { HumanReviewConsole } from "@/components/HumanReviewConsole";
import { ReportViewer } from "@/components/ReportViewer";
import { SatelliteIntelligenceView } from "@/components/SatelliteIntelligenceView";
import { EmptyState, LoadingSkeleton, SafeExternalLink } from "@/components/StateFeedback";
import InvestigationsPage from "@/app/investigations/page";
import NewInvestigationPage from "@/app/investigations/new/page";
import InvestigationDetailPage from "@/app/investigations/[id]/page";
import { ApiClientError, defaultApiClient } from "@/lib/api";
import type { EvidenceRecord, InvestigationStateSnapshot } from "@/lib/types";

const INV_ID = "11111111-1111-4111-8111-111111111111";
const ACT_ID = "22222222-2222-4222-8222-222222222222";
const EV_OBS = "33333333-3333-4333-8333-333333333333";
const EV_CALC = "44444444-4444-4444-8444-444444444444";

const SAMPLE_SNAPSHOT: InvestigationStateSnapshot = {
  investigation: {
    investigation_id: INV_ID,
    status: "AWAITING_HUMAN_REVIEW",
    scope: {
      title: "Test Canopy Monitoring AOI",
      description: "Check potential vegetation change carefully.",
      area_of_interest: {
        geometry_type: "BoundingBox",
        coordinates: [77.58, 12.96, 77.59, 12.97],
        coordinate_reference_system: "EPSG:4326",
      },
      requested_start_date: "2025-01-01T00:00:00Z",
      requested_end_date: "2025-12-31T00:00:00Z",
    },
    created_by: "tester",
    created_at: "2026-12-12T10:00:00Z",
    updated_at: "2026-12-12T10:05:00Z",
  },
  version: 4,
  transition_history: [],
};

const SAMPLE_EVIDENCE: EvidenceRecord[] = [
  {
    evidence_id: EV_OBS,
    investigation_id: INV_ID,
    evidence_type: "OBS",
    provenance: {
      source: "Earth Search STAC",
      source_url: "https://earth-search.aws.element84.com/v1",
      retrieval_timestamp: "2026-12-12T10:01:00Z",
      relevant_observation_date: "2025-02-01T00:00:00Z",
    },
    observation_or_exact_text: "Sentinel-2 pair selected <script>alert('xss')</script>",
    method_and_parameters: { threshold: 0.2 },
    structured_result: { product_id: "S2A_TEST_1", bbox: [77.58, 12.96, 77.59, 12.97] },
    verification_status: "UNVERIFIED",
    related_evidence_ids: [],
    relationships: [],
  },
  {
    evidence_id: EV_CALC,
    investigation_id: INV_ID,
    evidence_type: "CALC",
    provenance: {
      source: "EarthTrace NDVI Processor",
      source_file_reference: "raster://calc.json",
      retrieval_timestamp: "2026-12-12T10:02:00Z",
    },
    observation_or_exact_text: "18.5% potential spectral vegetation change detected.",
    method_and_parameters: { method: "NDVI_DIFFERENCE_THRESHOLD" },
    structured_result: {
      data_designation: "SYNTHETIC",
      percent_valid_area_affected: 18.5,
      potential_change_area_m2: 18500,
    },
    verification_status: "UNVERIFIED",
    related_evidence_ids: [EV_OBS],
    relationships: [{ related_evidence_id: EV_OBS, relationship_type: "DERIVED_FROM" }],
  },
];

describe("EarthTrace Phase 6 UI Components & Workflows", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    pushMock.mockReset();
  });

  afterEach(() => {
    cleanup();
  });

  it("renders all 11 navigation links cleanly and supports responsive mobile drawer", () => {
    render(
      <AppShell>
        <div>Body</div>
      </AppShell>,
    );
    expect(MAIN_NAV_ITEMS).toHaveLength(11);
    for (const item of MAIN_NAV_ITEMS) {
      const link = screen.getByRole("link", { name: item.label });
      expect(link).toHaveAttribute("href", item.href);
    }
    const openBtn = screen.getByRole("button", { name: "Open navigation" });
    fireEvent.click(openBtn);
    expect(screen.getByRole("button", { name: "Close navigation" })).toBeInTheDocument();
  });

  it("renders loading skeletons, empty states, and blocks unsafe javascript links", () => {
    render(
      <div>
        <LoadingSkeleton rows={3} />
        <EmptyState title="Empty Ledger" description="Nothing persisted" />
        <SafeExternalLink url="javascript:alert(1)" />
      </div>,
    );
    expect(screen.getByLabelText("Loading content")).toBeInTheDocument();
    expect(screen.getByText("Empty Ledger")).toBeInTheDocument();
    expect(screen.getByText(/Blocked unsafe reference/)).toBeInTheDocument();
  });

  it("renders Investigations Dashboard from backend list and shows error banner on failure", async () => {
    const spy = vi.spyOn(defaultApiClient, "listInvestigations").mockRejectedValueOnce(
      new ApiClientError(503, "DB.DOWN", "Storage offline"),
    );
    render(<InvestigationsPage />);
    await waitFor(() => expect(screen.getByText(/Storage offline/)).toBeInTheDocument());

    spy.mockResolvedValueOnce({
      count: 1,
      items: [
        {
          investigation: SAMPLE_SNAPSHOT.investigation,
          version: 4,
          evidence_count: 8,
          observation_count: 2,
          change_count: 1,
          conflict_count: 1,
          latest_activity_at: "2026-12-12T10:05:00Z",
          potential_change_percent: 18.5,
          potential_change_area_m2: 18500,
          data_designation: "SYNTHETIC",
          review_status: "PENDING",
          has_report: true,
        },
      ],
    });
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByText("Test Canopy Monitoring AOI")).toBeInTheDocument());
    expect(screen.getAllByText("AWAITING_HUMAN_REVIEW").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("18.50%")).toBeInTheDocument();
  });

  it("validates AOI via backend service and blocks creation until valid geometry passes", async () => {
    const validateSpy = vi
      .spyOn(defaultApiClient, "validateAoi")
      .mockResolvedValueOnce({
        valid: false,
        supports_satellite_raster_analysis: false,
        error_code: "SATELLITE.AOI_INVALID",
        message: "GeoJSON AOI failed ring closure, topology, or range checks.",
      })
      .mockResolvedValueOnce({
        valid: true,
        area_of_interest: SAMPLE_SNAPSHOT.investigation.scope.area_of_interest,
        geojson_geometry: { type: "Polygon", coordinates: [] },
        area_km2: 1.25,
        supports_satellite_raster_analysis: true,
        message: "Valid Polygon AOI (1.2500 km^2).",
      });
    const createSpy = vi
      .spyOn(defaultApiClient, "createInvestigation")
      .mockResolvedValueOnce(SAMPLE_SNAPSHOT.investigation);

    render(<NewInvestigationPage />);
    const submitBtn = screen.getByRole("button", { name: "Create Investigation" });
    expect(submitBtn).toBeDisabled();
    // L-2: GeoJSON polygon live preview renders on SVG map immediately before validation
    const previewMap = screen.getByRole("img", { name: "Investigation Area of Interest and Observation Map" });
    expect(previewMap.querySelectorAll("polygon").length).toBeGreaterThanOrEqual(1);

    fireEvent.change(screen.getByLabelText("Title (3–200 chars)"), {
      target: { value: "AOI Test Case" },
    });
    fireEvent.change(screen.getByLabelText("Description & Investigative Purpose"), {
      target: { value: "Check invalid geometry blocking." },
    });

    fireEvent.click(screen.getByRole("button", { name: "Validate Geometry via Backend" }));
    await waitFor(() => expect(screen.getByText(/Invalid AOI Rejected/)).toBeInTheDocument());
    expect(submitBtn).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Validate Geometry via Backend" }));
    await waitFor(() => expect(screen.getByText(/AOI Validated/)).toBeInTheDocument());
    expect(submitBtn).toBeEnabled();

    fireEvent.click(submitBtn);
    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1));
    expect(validateSpy).toHaveBeenCalledTimes(2);
    expect(pushMock).toHaveBeenCalledWith(`/investigations/${INV_ID}`);
  });

  it("renders Evidence Ledger safely (no XSS execution) and navigates typed relationships", async () => {
    vi.spyOn(defaultApiClient, "getEvidence").mockResolvedValue({
      investigation_id: INV_ID,
      count: 2,
      records: SAMPLE_EVIDENCE,
    });
    render(<EvidenceLedgerView investigationId={INV_ID} />);
    await waitFor(() =>
      expect(screen.getAllByText(/Sentinel-2 pair selected/).length).toBeGreaterThanOrEqual(1),
    );
    expect(screen.getAllByText(/<script>alert\('xss'\)<\/script>/).length).toBeGreaterThanOrEqual(1);
    expect(document.querySelector("script")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /CALC \(1\)/ }));
    await waitFor(() => expect(screen.getByText(/DERIVED_FROM → 33333333/)).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: /DERIVED_FROM → 33333333/ }));
    await waitFor(() => expect(screen.getByText(EV_OBS)).toBeInTheDocument());
  });

  it("renders Auditor Findings and preserves read-only objection state", async () => {
    vi.spyOn(defaultApiClient, "getObjections").mockResolvedValue({
      investigation_id: INV_ID,
      count: 1,
      records: [
        {
          evidence_id: "55555555-5555-4555-8555-555555555555",
          investigation_id: INV_ID,
          evidence_type: "CONFLICT",
          provenance: { source: "Skeptical Evidence Auditor", source_file_reference: "audit://obj", retrieval_timestamp: "2026-12-12T10:03:00Z" },
          observation_or_exact_text: "Unsupported causal claim",
          method_and_parameters: {},
          structured_result: {
            objection_id: "66666666-6666-4666-8666-666666666666",
            claim_being_challenged: "Fire caused clearing",
            reason: "Temporal correlation is not causal proof.",
            severity: "BLOCKER",
            additional_evidence_required: "Field inspection",
            recommended_correction: "Downgrade to hypothesis",
            resolution_status: "ESCALATED_TO_HUMAN_REVIEW",
            relevant_evidence_ids: [EV_CALC],
          },
          verification_status: "CONTRADICTED",
          related_evidence_ids: [EV_CALC],
          relationships: [],
        },
      ],
    });
    vi.spyOn(defaultApiClient, "getEvidence").mockResolvedValue({
      investigation_id: INV_ID,
      count: 0,
      records: [],
    });
    render(<AuditorFindingsView investigationId={INV_ID} />);
    await waitFor(() => expect(screen.getByText("Fire caused clearing")).toBeInTheDocument());
    expect(screen.getByText("Severity: BLOCKER")).toBeInTheDocument();
    expect(screen.getByText("Resolution: ESCALATED_TO_HUMAN_REVIEW")).toBeInTheDocument();
  });

  it("handles Human Review approvals, stale 409 rejections, and unauthenticated 401 errors cleanly", async () => {
    vi.spyOn(defaultApiClient, "getInvestigation").mockResolvedValue(SAMPLE_SNAPSHOT);
    vi.spyOn(defaultApiClient, "getEvidence").mockResolvedValue({
      investigation_id: INV_ID,
      count: 2,
      records: SAMPLE_EVIDENCE,
    });
    vi.spyOn(defaultApiClient, "getApprovals").mockResolvedValue({
      investigation_id: INV_ID,
      count: 0,
      records: [],
      pending_actions: [
        {
          action_id: ACT_ID,
          investigation_id: INV_ID,
          action_type: "submit_public_records_request",
          canonical_parameters: { draft_id: "d1", target_authority: "Env Dept" },
          action_hash: "a".repeat(64),
        },
      ],
    });
    const submitAppSpy = vi
      .spyOn(defaultApiClient, "submitApproval")
      .mockRejectedValueOnce(new ApiClientError(409, "APPROVAL.PARAMETERS_CHANGED", "Stale parameter hash mismatch"))
      .mockRejectedValueOnce(new ApiClientError(401, "APPROVAL.REVIEWER_UNAUTHENTICATED", "Reviewer unauthenticated"));

    render(<HumanReviewConsole investigationId={INV_ID} />);
    await waitFor(() => expect(screen.getByText("submit_public_records_request")).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText("Reviewer Identity"), { target: { value: "spoofed-user" } });
    fireEvent.click(screen.getByRole("button", { name: "Approve Action" }));
    fireEvent.click(screen.getByRole("button", { name: "Submit APPROVED" }));
    await waitFor(() => expect(screen.getByText(/APPROVAL.PARAMETERS_CHANGED/)).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: "Reject Action" }));
    fireEvent.click(screen.getByRole("button", { name: "Submit REJECTED" }));
    await waitFor(() => expect(screen.getByText(/APPROVAL.REVIEWER_UNAUTHENTICATED/)).toBeInTheDocument());
    expect(submitAppSpy).toHaveBeenCalledTimes(2);
  });

  it("renders 17-section report with cautious conclusion and Audit History read-only log", async () => {
    const sections: Record<string, string> = {
      executive_summary: "Executive summary text",
      investigation_location: "Location details",
      investigation_scope: "Scope details",
      satellite_observations: "OBS details",
      acquisition_dates: "2025-02-01 to 2025-10-01",
      geospatial_methodology: "NDVI difference threshold",
      detected_changes: "18.5% potential change",
      alternative_explanations: "Seasonal / agriculture hypotheses",
      official_records_reviewed: "None online",
      jurisdictional_findings: "Uncertain jurisdiction",
      missing_records: "Missing permit files",
      conflicting_evidence: "1 conflict",
      skeptical_audit_findings: "Escalated",
      evidence_limitations: "NDVI != deforestation",
      confidence_assessment: "Unverified",
      human_review_requirements: "Requires reviewer signoff",
      recommended_next_actions: "Field verification",
    };
    vi.spyOn(defaultApiClient, "getReport").mockResolvedValue({
      investigation_id: INV_ID,
      report_evidence_id: EV_OBS,
      report: {
        report_id: "77777777-7777-4777-8777-777777777777",
        investigation_id: INV_ID,
        generated_at: "2026-12-12T10:04:00Z",
        cautious_conclusion: "Not explained by available records",
        sections: sections as never,
        material_claims: [
          {
            claim_id: "88888888-8888-4888-8888-888888888888",
            statement: "Potential vegetation change measured at 18.5%",
            claim_type: "CALCULATION",
            evidence_ids: [EV_CALC],
            evidence_types: ["CALC"],
          },
        ],
        evidence_by_type: { OBS: [EV_OBS], CALC: [EV_CALC] },
        unresolved_conflicts: [],
        is_finalizable: false,
        blocking_reasons: ["Authenticated HUMAN review decision required."],
      },
    });
    vi.spyOn(defaultApiClient, "getEvidence").mockResolvedValue({
      investigation_id: INV_ID,
      count: 2,
      records: SAMPLE_EVIDENCE,
    });
    vi.spyOn(defaultApiClient, "getAudit").mockResolvedValue({
      investigation_id: INV_ID,
      count: 1,
      events: [
        {
          event_id: "99999999-9999-4999-8999-999999999999",
          investigation_id: INV_ID,
          actor: "approval_service",
          actor_type: "SYSTEM",
          event_type: "SECURITY_DECISION",
          timestamp: "2026-12-12T10:05:00Z",
          evidence_ids: [],
          details: { decision: "DENIED" },
        },
      ],
    });

    render(
      <div>
        <ReportViewer investigationId={INV_ID} />
        <AuditHistoryView investigationId={INV_ID} />
        <GeoInvestigationMap
          aoi={SAMPLE_SNAPSHOT.investigation.scope.area_of_interest}
          observations={[SAMPLE_EVIDENCE[0]]}
          changes={[SAMPLE_EVIDENCE[1]]}
        />
      </div>,
    );

    await waitFor(() =>
      expect(screen.getByText("Not explained by available records")).toBeInTheDocument(),
    );
    expect(screen.getByText("17. Recommended Next Actions")).toBeInTheDocument();
    expect(screen.getAllByText(/SECURITY_DECISION/).length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText(/Unavailable layers: NBR/)).toBeInTheDocument();
  });

  it("enforces read-only authoritative provenance without manual editing and persists cancellation reason cleanly", async () => {
    vi.spyOn(defaultApiClient, "getInvestigation")
      .mockResolvedValueOnce({
        ...SAMPLE_SNAPSHOT,
        investigation: { ...SAMPLE_SNAPSHOT.investigation, status: "CREATED" },
      })
      .mockResolvedValueOnce({
        ...SAMPLE_SNAPSHOT,
        investigation: { ...SAMPLE_SNAPSHOT.investigation, status: "AWAITING_HUMAN_REVIEW" },
        version: 4,
      })
      .mockResolvedValueOnce({
        ...SAMPLE_SNAPSHOT,
        investigation: { ...SAMPLE_SNAPSHOT.investigation, status: "CANCELLED" },
        version: 5,
        transition_history: [
          {
            transition_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            investigation_id: INV_ID,
            actor: "human-investigator",
            actor_type: "HUMAN",
            timestamp: "2026-12-12T10:10:00Z",
            previous_state: "CREATED",
            next_state: "CANCELLED",
            reason: "Duplicate case superseded",
            version: 5,
          },
        ],
      });
    vi.spyOn(defaultApiClient, "getObservations").mockResolvedValue({
      investigation_id: INV_ID,
      count: 0,
      records: [],
    });
    vi.spyOn(defaultApiClient, "getChanges").mockResolvedValue({
      investigation_id: INV_ID,
      count: 0,
      records: [],
    });
    vi.spyOn(defaultApiClient, "getProgress").mockResolvedValue({
      investigation_id: INV_ID,
      status: "CANCELLED",
      version: 5,
      checkpoint: { cancellation_reason: "Duplicate case superseded" },
    });
    vi.spyOn(defaultApiClient, "getProvenance").mockResolvedValue({
      status: "REAL",
      reason: "Verified real Earth Search HTTPS provenance.",
      verified_source_urls: ["https://earth-search.aws.element84.com/v1/collections/sentinel-2-l2a"],
      acquisition_dates: ["2025-02-01T00:00:00Z"],
      conflict_details: [],
    });
    const runSpy = vi
      .spyOn(defaultApiClient, "runInvestigation")
      .mockResolvedValue({ final_state: "AWAITING_HUMAN_REVIEW" });
    const cancelSpy = vi
      .spyOn(defaultApiClient, "cancelInvestigation")
      .mockResolvedValue({
        ...SAMPLE_SNAPSHOT,
        investigation: { ...SAMPLE_SNAPSHOT.investigation, status: "CANCELLED" },
      });

    const paramsPromise = Promise.resolve({ id: INV_ID });
    await act(async () => {
      render(
        <React.Suspense fallback={<div>Loading</div>}>
          <InvestigationDetailPage params={paramsPromise} />
        </React.Suspense>,
      );
    });
    await waitFor(() =>
      expect(screen.getByText("Test Canopy Monitoring AOI")).toBeInTheDocument(),
    );

    // No manual data designation editing dropdown exists; authoritative backend provenance badge is shown
    expect(screen.queryByLabelText("Workflow data designation")).not.toBeInTheDocument();
    expect(screen.getByText("Provenance: REAL")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Run Investigation Workflow" }));
    await waitFor(() => expect(runSpy).toHaveBeenCalledTimes(1));
    expect("data_designation" in (runSpy.mock.calls[0][1] || {})).toBe(false);

    // Cancellation rejects whitespace/empty reason locally before calling backend, then persists valid reason
    fireEvent.click(screen.getByRole("button", { name: "Cancel Investigation" }));
    const reasonInput = screen.getByLabelText("Cancellation Reason");
    fireEvent.change(reasonInput, { target: { value: "   " } });
    const confirmCancelButtons = screen.getAllByRole("button", { name: "Cancel Investigation" });
    fireEvent.click(confirmCancelButtons[confirmCancelButtons.length - 1]);
    expect(screen.getByText(/Cancellation reason is required/)).toBeInTheDocument();
    expect(cancelSpy).not.toHaveBeenCalled();

    fireEvent.change(reasonInput, { target: { value: "Duplicate case superseded" } });
    fireEvent.click(confirmCancelButtons[confirmCancelButtons.length - 1]);
    await waitFor(() => expect(cancelSpy).toHaveBeenCalledTimes(1));
    expect(cancelSpy).toHaveBeenCalledWith(INV_ID, {
      actor: "human-investigator",
      reason: "Duplicate case superseded",
    });

    // Persisted cancellation reason banner renders after reload
    await waitFor(() =>
      expect(screen.getByText(/Persisted Reason: Duplicate case superseded/)).toBeInTheDocument(),
    );
  });

  it("renders multi-hole AOI identically pre/post validation, fits to exterior boundary, and aligns Report/Satellite provenance", async () => {
    const rawTwoHoleGeoJson = {
      type: "Polygon",
      coordinates: [
        [[77.58, 12.96], [77.62, 12.96], [77.62, 13.0], [77.58, 13.0], [77.58, 12.96]],
        [[77.585, 12.965], [77.595, 12.965], [77.595, 12.975], [77.585, 12.975], [77.585, 12.965]],
        [[77.6, 12.98], [77.61, 12.98], [77.61, 12.99], [77.6, 12.99], [77.6, 12.98]],
      ],
    };
    const validatedTwoHoleAoi = {
      geometry_type: "Polygon" as const,
      coordinates: [77.58, 12.96, 77.62, 12.96, 77.62, 13.0, 77.58, 13.0, 77.58, 12.96],
      interior_rings: [
        [77.585, 12.965, 77.595, 12.965, 77.595, 12.975, 77.585, 12.975, 77.585, 12.965],
        [77.6, 12.98, 77.61, 12.98, 77.61, 12.99, 77.6, 12.99, 77.6, 12.98],
      ],
      coordinate_reference_system: "EPSG:4326",
    };

    const { rerender } = render(
      <GeoInvestigationMap
        previewGeoJson={rawTwoHoleGeoJson}
        observations={[
          {
            ...SAMPLE_EVIDENCE[0],
            structured_result: { product_id: "S2_WIDE", bbox: [75.0, 10.0, 80.0, 15.0] },
          },
        ]}
      />,
    );
    const prePoints = screen.getByTestId("aoi-exterior-polygon").getAttribute("points");
    const prePath = screen.getByTestId("aoi-cutout-path").getAttribute("d");
    expect(screen.getAllByTestId("aoi-hole-polygon")).toHaveLength(2);
    // Exterior bounds fit around [77.58..77.62] even with a wide [75..80] satellite footprint
    expect(screen.getByText(/View: \[77\.570, 12\.950\] \.\. \[77\.630, 13\.010\]/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Zoom +" }));
    expect(screen.getByText(/1\.4x/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Fit AOI" }));
    expect(screen.getByText(/1\.0x/)).toBeInTheDocument();

    rerender(
      <GeoInvestigationMap
        aoi={validatedTwoHoleAoi}
        observations={[
          {
            ...SAMPLE_EVIDENCE[0],
            structured_result: { product_id: "S2_WIDE", bbox: [75.0, 10.0, 80.0, 15.0] },
          },
        ]}
      />,
    );
    expect(screen.getByTestId("aoi-exterior-polygon").getAttribute("points")).toBe(prePoints);
    expect(screen.getByTestId("aoi-cutout-path").getAttribute("d")).toBe(prePath);

    // Satellite view and Report viewer display the same authoritative CONFLICTING / UNKNOWN provenance
    vi.spyOn(defaultApiClient, "getInvestigation").mockResolvedValue(SAMPLE_SNAPSHOT);
    vi.spyOn(defaultApiClient, "getObservations").mockResolvedValue({
      investigation_id: INV_ID,
      count: 0,
      records: [],
      provenance: {
        status: "CONFLICTING",
        reason: "Mixed REAL and SYNTHETIC records.",
        verified_source_urls: [],
        acquisition_dates: [],
        conflict_details: ["Mismatch"],
      },
    });
    vi.spyOn(defaultApiClient, "getChanges").mockResolvedValue({
      investigation_id: INV_ID,
      count: 0,
      records: [],
      provenance: {
        status: "CONFLICTING",
        reason: "Mixed REAL and SYNTHETIC records.",
        verified_source_urls: [],
        acquisition_dates: [],
        conflict_details: ["Mismatch"],
      },
    });
    vi.spyOn(defaultApiClient, "getReport").mockResolvedValue({
      investigation_id: INV_ID,
      report_evidence_id: EV_OBS,
      provenance: {
        status: "CONFLICTING",
        reason: "Mixed REAL and SYNTHETIC records.",
        verified_source_urls: [],
        acquisition_dates: [],
        conflict_details: ["Mismatch"],
      },
      report: {
        report_id: "77777777-7777-4777-8777-777777777777",
        investigation_id: INV_ID,
        generated_at: "2026-12-12T10:04:00Z",
        cautious_conclusion: "Insufficient evidence",
        sections: {
          executive_summary: "Summary",
          investigation_location: "Loc",
          investigation_scope: "Scope",
          satellite_observations: "Obs",
          acquisition_dates: "Dates",
          geospatial_methodology: "NDVI",
          detected_changes: "None",
          alternative_explanations: "Alt",
          official_records_reviewed: "None",
          jurisdictional_findings: "None",
          missing_records: "Missing",
          conflicting_evidence: "Conflict",
          skeptical_audit_findings: "Audit",
          evidence_limitations: "Limits",
          confidence_assessment: "CONFLICTING",
          human_review_requirements: "Required",
          recommended_next_actions: "Verify",
        },
        material_claims: [],
        evidence_by_type: {},
        unresolved_conflicts: [],
        is_finalizable: false,
        blocking_reasons: ["Conflict"],
      },
    });
    vi.spyOn(defaultApiClient, "getEvidence").mockResolvedValue({
      investigation_id: INV_ID,
      count: 0,
      records: [],
    });

    render(
      <div>
        <SatelliteIntelligenceView investigationId={INV_ID} />
        <ReportViewer investigationId={INV_ID} />
      </div>,
    );
    await waitFor(() =>
      expect(screen.getAllByText("Provenance: CONFLICTING")).toHaveLength(2),
    );
  });
});
