import type {
  AOIValidateResponse,
  ApprovalContract,
  ApprovalDecision,
  ApprovalListResponse,
  AreaOfInterest,
  AuditListResponse,
  AuthoritativeProvenanceSummary,
  EvidenceListResponse,
  EvidenceType,
  HealthStatusResponse,
  HumanReviewOutcome,
  HumanReviewSubmissionResponse,
  InvestigationListResponse,
  InvestigationMetadata,
  InvestigationProgressResponse,
  InvestigationStateSnapshot,
  InvestigationStatus,
  ReportResponse,
  SandcoveryExecutionLogResponse,
  SandcoverySpendingPolicy,
  SettingsStatusResponse,
  WellknownDiscoveryResult,
} from "./types";

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;
  readonly retryable: boolean;

  constructor(status: number, code: string, message: string, retryable = false) {
    super(message);
    this.name = "ApiClientError";
    this.status = status;
    this.code = code;
    this.retryable = retryable;
  }
}

export function getDefaultApiBaseUrl(): string {
  const configured =
    typeof process !== "undefined" ? process.env.NEXT_PUBLIC_EARTHTRACE_API_URL : undefined;
  return (configured && configured.trim()) || "http://127.0.0.1:8000";
}

function parseIpv4Octets(host: string): [number, number, number, number] | null {
  const parts = host.split(".");
  if (parts.length !== 4) return null;
  const octets: number[] = [];
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return null;
    const n = Number(part);
    if (!Number.isInteger(n) || n < 0 || n > 255) return null;
    octets.push(n);
  }
  return [octets[0], octets[1], octets[2], octets[3]];
}

function isNonPublicIpv4(octets: [number, number, number, number]): boolean {
  const [a, b, c] = octets;
  if (a === 0) return true; // 0.0.0.0/8 ("this network")
  if (a === 10) return true; // 10.0.0.0/8 (RFC 1918)
  if (a === 100 && b >= 64 && b <= 127) return true; // 100.64.0.0/10 (RFC 6598 CGNAT)
  if (a === 127) return true; // 127.0.0.0/8 (loopback)
  if (a === 169 && b === 254) return true; // 169.254.0.0/16 (link-local / cloud metadata)
  if (a === 172 && b >= 16 && b <= 31) return true; // 172.16.0.0/12 (RFC 1918)
  if (a === 192 && b === 0 && c === 0) return true; // 192.0.0.0/24 (IETF protocol assignments)
  if (a === 192 && b === 0 && c === 2) return true; // 192.0.2.0/24 (TEST-NET-1)
  if (a === 192 && b === 88 && c === 99) return true; // 192.88.99.0/24 (deprecated 6to4 relay)
  if (a === 192 && b === 168) return true; // 192.168.0.0/16 (RFC 1918)
  if (a === 198 && (b === 18 || b === 19)) return true; // 198.18.0.0/15 (benchmarking)
  if (a === 198 && b === 51 && c === 100) return true; // 198.51.100.0/24 (TEST-NET-2)
  if (a === 203 && b === 0 && c === 113) return true; // 203.0.113.0/24 (TEST-NET-3)
  if (a >= 224) return true; // 224.0.0.0/4 multicast + 240.0.0.0/4 reserved/broadcast
  return false;
}

function parseIpv6Groups(rawHost: string): number[] | null {
  let addr = rawHost;
  if (addr.startsWith("[") && addr.endsWith("]")) {
    addr = addr.slice(1, -1);
  }
  if (!addr.includes(":")) return null;
  if (addr.includes("%")) return []; // Zone identifiers are host/link-local scoped

  const dblSplit = addr.split("::");
  if (dblSplit.length > 2) return null;

  const parseSegmentList = (seg: string): number[] | null => {
    if (!seg) return [];
    const tokens = seg.split(":");
    const out: number[] = [];
    for (let idx = 0; idx < tokens.length; idx += 1) {
      const tok = tokens[idx];
      if (tok.includes(".")) {
        if (idx !== tokens.length - 1) return null;
        const ipv4 = parseIpv4Octets(tok);
        if (!ipv4) return null;
        out.push((ipv4[0] << 8) | ipv4[1], (ipv4[2] << 8) | ipv4[3]);
      } else {
        if (!/^[0-9a-f]{1,4}$/i.test(tok)) return null;
        out.push(Number.parseInt(tok, 16));
      }
    }
    return out;
  };

  const head = parseSegmentList(dblSplit[0]);
  if (head === null) return null;

  if (dblSplit.length === 1) {
    return head.length === 8 ? head : null;
  }

  const tail = parseSegmentList(dblSplit[1]);
  if (tail === null) return null;
  const missing = 8 - (head.length + tail.length);
  if (missing < 1) return null;
  return [...head, ...new Array<number>(missing).fill(0), ...tail];
}

function isNonPublicIpv6(groups: number[]): boolean {
  if (groups.length !== 8) return true;
  const allZeroPrefix6 = groups.slice(0, 6).every((g) => g === 0);
  const allZeroPrefix5 = groups.slice(0, 5).every((g) => g === 0);

  if (groups.every((g) => g === 0)) return true; // :: unspecified
  if (allZeroPrefix6 && groups[6] === 0 && groups[7] === 1) return true; // ::1 loopback
  if (allZeroPrefix6) return true; // ::/96 IPv4-compatible / unspecified block
  if (allZeroPrefix5 && groups[5] === 0xffff) {
    // ::ffff:0:0/96 IPv4-mapped IPv6
    const mapped: [number, number, number, number] = [
      (groups[6] >> 8) & 0xff,
      groups[6] & 0xff,
      (groups[7] >> 8) & 0xff,
      groups[7] & 0xff,
    ];
    return isNonPublicIpv4(mapped);
  }
  if (groups[0] === 0x0064 && groups[1] === 0xff9b && groups.slice(2, 6).every((g) => g === 0)) {
    // 64:ff9b::/96 NAT64 embedded IPv4
    const nat64: [number, number, number, number] = [
      (groups[6] >> 8) & 0xff,
      groups[6] & 0xff,
      (groups[7] >> 8) & 0xff,
      groups[7] & 0xff,
    ];
    return isNonPublicIpv4(nat64);
  }
  if ((groups[0] & 0xfe00) === 0xfc00) return true; // fc00::/7 unique local
  if ((groups[0] & 0xffc0) === 0xfe80) return true; // fe80::/10 link-local
  if ((groups[0] & 0xff00) === 0xff00) return true; // ff00::/8 multicast
  if (groups[0] === 0x2001 && groups[1] === 0x0db8) return true; // 2001:db8::/32 documentation
  if (groups[0] === 0x0100 && groups[1] === 0 && groups[2] === 0 && groups[3] === 0) return true; // 100::/64 discard
  return false;
}

/**
 * Validate untrusted external URLs strictly for safe link rendering.
 * Never allows unsafe schemes, embedded credentials, non-public IPv4/IPv6 ranges,
 * IPv4-mapped IPv6 addresses, or local/internal DNS suffixes.
 */
export function isSafeExternalHttpUrl(rawUrl: string | null | undefined): boolean {
  if (!rawUrl || typeof rawUrl !== "string") {
    return false;
  }
  try {
    const parsed = new URL(rawUrl.trim());
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
      return false;
    }
    if (parsed.username || parsed.password) {
      return false;
    }
    const rawHost = parsed.hostname.toLowerCase().replace(/\.+$/, "");
    if (!rawHost) {
      return false;
    }
    if (
      rawHost === "localhost" ||
      rawHost.endsWith(".localhost") ||
      rawHost.endsWith(".local") ||
      rawHost.endsWith(".internal") ||
      rawHost.endsWith(".arpa")
    ) {
      return false;
    }

    if (rawHost.startsWith("[") || rawHost.includes(":")) {
      const ipv6 = parseIpv6Groups(rawHost);
      return ipv6 !== null && !isNonPublicIpv6(ipv6);
    }

    const ipv4 = parseIpv4Octets(rawHost);
    if (ipv4 !== null) {
      return !isNonPublicIpv4(ipv4);
    }

    // Require at least one dot for non-IP public DNS names to block bare intranet hosts.
    return rawHost.includes(".");
  } catch {
    return false;
  }
}

export class EarthTraceApiClient {
  readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;

  constructor(baseUrl?: string, fetchImpl?: typeof fetch) {
    this.baseUrl = (baseUrl || getDefaultApiBaseUrl()).replace(/\/+$/, "");
    this.fetchImpl = fetchImpl || ((...args) => fetch(...args));
  }

  private async request<T>(path: string, init?: RequestInit): Promise<T> {
    const url = `${this.baseUrl}${path}`;
    let response: Response;
    try {
      response = await this.fetchImpl(url, {
        ...init,
        headers: {
          "Content-Type": "application/json",
          ...(init?.headers || {}),
        },
        cache: "no-store",
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Network request failed";
      throw new ApiClientError(0, "NETWORK.UNAVAILABLE", `Backend unreachable: ${msg}`, true);
    }

    let body: unknown = null;
    const text = await response.text();
    if (text) {
      try {
        body = JSON.parse(text);
      } catch {
        body = text;
      }
    }

    if (!response.ok) {
      let code = `HTTP.${response.status}`;
      let message = `Request failed with HTTP ${response.status}.`;
      let retryable = response.status >= 500 || response.status === 429;
      if (body && typeof body === "object" && "detail" in body) {
        const detail = (body as { detail: unknown }).detail;
        if (typeof detail === "string") {
          message = detail;
        } else if (detail && typeof detail === "object") {
          const obj = detail as Record<string, unknown>;
          if (typeof obj.code === "string") code = obj.code;
          if (typeof obj.message === "string") message = obj.message;
          if (typeof obj.retryable === "boolean") retryable = obj.retryable;
        } else if (Array.isArray(detail) && detail.length > 0) {
          message = JSON.stringify(detail);
          code = "VALIDATION.REQUEST_INVALID";
        }
      }
      throw new ApiClientError(response.status, code, message, retryable);
    }

    return body as T;
  }

  getHealth(): Promise<HealthStatusResponse> {
    return this.request<HealthStatusResponse>("/health");
  }

  getSettings(): Promise<SettingsStatusResponse> {
    return this.request<SettingsStatusResponse>("/settings");
  }

  validateAoi(input: {
    area_of_interest?: AreaOfInterest;
    geojson?: Record<string, unknown>;
    crs?: string;
    maximum_area_km2?: number;
  }): Promise<AOIValidateResponse> {
    return this.request<AOIValidateResponse>("/aoi/validate", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  listInvestigations(params?: {
    status?: InvestigationStatus | "";
    search?: string;
    limit?: number;
  }): Promise<InvestigationListResponse> {
    const sp = new URLSearchParams();
    if (params?.status) sp.set("status", params.status);
    if (params?.search) sp.set("search", params.search);
    if (params?.limit) sp.set("limit", String(params.limit));
    const q = sp.toString();
    return this.request<InvestigationListResponse>(`/investigations${q ? `?${q}` : ""}`);
  }

  createInvestigation(payload: {
    scope: {
      title: string;
      description: string;
      area_of_interest: AreaOfInterest;
      requested_start_date?: string | null;
      requested_end_date?: string | null;
    };
    created_by: string;
  }): Promise<InvestigationMetadata> {
    return this.request<InvestigationMetadata>("/investigations", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  getInvestigation(investigationId: string): Promise<InvestigationStateSnapshot> {
    return this.request<InvestigationStateSnapshot>(`/investigations/${investigationId}`);
  }

  getProgress(investigationId: string): Promise<InvestigationProgressResponse> {
    return this.request<InvestigationProgressResponse>(`/investigations/${investigationId}/progress`);
  }

  runInvestigation(
    investigationId: string,
    payload: {
      start_date: string;
      end_date: string;
      maximum_cloud_cover_percent?: number;
      minimum_temporal_separation_days?: number;
      ndvi_change_threshold?: number;
      minimum_valid_pixels?: number;
      minimum_valid_pixel_fraction?: number;
      require_cloud_mask?: boolean;
      allow_reprojection?: boolean;
      discover_external_capabilities?: boolean;
      idempotency_key?: string;
    },
  ): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>(`/investigations/${investigationId}/run`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  getProvenance(investigationId: string): Promise<AuthoritativeProvenanceSummary> {
    return this.request<AuthoritativeProvenanceSummary>(`/investigations/${investigationId}/provenance`);
  }

  cancelInvestigation(
    investigationId: string,
    payload: { actor: string; reason: string },
  ): Promise<InvestigationStateSnapshot> {
    return this.request<InvestigationStateSnapshot>(`/investigations/${investigationId}/cancel`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  getEvidence(
    investigationId: string,
    evidenceType?: EvidenceType | "",
    limit = 200,
  ): Promise<EvidenceListResponse> {
    const sp = new URLSearchParams({ limit: String(limit) });
    if (evidenceType) sp.set("evidence_type", evidenceType);
    return this.request<EvidenceListResponse>(
      `/investigations/${investigationId}/evidence?${sp.toString()}`,
    );
  }

  getObservations(investigationId: string): Promise<EvidenceListResponse> {
    return this.request<EvidenceListResponse>(`/investigations/${investigationId}/observations`);
  }

  getChanges(investigationId: string): Promise<EvidenceListResponse> {
    return this.request<EvidenceListResponse>(`/investigations/${investigationId}/changes`);
  }

  getHypotheses(investigationId: string): Promise<EvidenceListResponse> {
    return this.request<EvidenceListResponse>(`/investigations/${investigationId}/hypotheses`);
  }

  getObjections(investigationId: string): Promise<EvidenceListResponse> {
    return this.request<EvidenceListResponse>(`/investigations/${investigationId}/objections`);
  }

  getApprovals(investigationId: string): Promise<ApprovalListResponse> {
    return this.request<ApprovalListResponse>(`/investigations/${investigationId}/approvals`);
  }

  submitApproval(
    investigationId: string,
    payload: {
      action_type: string;
      canonical_parameters: Record<string, unknown>;
      action_id?: string | null;
      decision: ApprovalDecision;
      reviewer_identity: string;
      expires_at: string;
    },
  ): Promise<ApprovalContract> {
    return this.request<ApprovalContract>(`/investigations/${investigationId}/approvals`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  submitHumanReview(
    investigationId: string,
    payload: {
      reviewer_identity: string;
      decision: HumanReviewOutcome;
      related_evidence_ids: string[];
      comments?: string;
      complete_investigation: boolean;
      validation_evidence_id?: string | null;
    },
  ): Promise<HumanReviewSubmissionResponse> {
    return this.request<HumanReviewSubmissionResponse>(
      `/investigations/${investigationId}/human-review`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  }

  discoverWellknown(
    investigationId: string,
    payload: { verify_top_status?: boolean } = {},
  ): Promise<WellknownDiscoveryResult> {
    return this.request<WellknownDiscoveryResult>(
      `/investigations/${investigationId}/wellknown/discover`,
      {
        method: "POST",
        body: JSON.stringify({ queries: [], verify_top_status: payload.verify_top_status ?? true }),
      },
    );
  }

  executeSandcovery(
    investigationId: string,
    payload: {
      manifest: Record<string, unknown>;
      slug?: string;
      selected_slug?: string | null;
      ttl_seconds?: number;
      spending_policy?: SandcoverySpendingPolicy;
      max_estimated_micro_usd?: number | null;
      approval_id?: string | null;
      action_id?: string | null;
      idempotency_key?: string;
    },
  ): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>(
      `/investigations/${investigationId}/sandcovery/execute`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  }

  getReport(investigationId: string): Promise<ReportResponse> {
    return this.request<ReportResponse>(`/investigations/${investigationId}/report`);
  }

  getAudit(investigationId: string, limit = 200): Promise<AuditListResponse> {
    return this.request<AuditListResponse>(
      `/investigations/${investigationId}/audit?limit=${limit}`,
    );
  }

  getSandcoveryExecutions(): Promise<SandcoveryExecutionLogResponse> {
    return this.request<SandcoveryExecutionLogResponse>("/sandcovery/executions");
  }
}

export const defaultApiClient = new EarthTraceApiClient();
