export const API_BASE: string =
  import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1";

export interface ApiErrorDetail {
  code: string;
  message: string;
}

export interface ApiErrorEnvelope {
  error: ApiErrorDetail;
}

export class ApiClientError extends Error {
  status: number;
  code: string;
  error: ApiErrorDetail;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiClientError";
    this.status = status;
    this.code = code;
    this.error = { code, message };
  }
}

export interface GroundingLaunchRequest {
  keywords: string[];
  sources: string[];
  region?: string;
  languages?: string[];
  time_window_days: number;
  max_items_per_source?: number;
}

export interface SourceProgress {
  collected: number;
  target: number;
}

export interface GroundingStatusResponse {
  job_id: string;
  status: "queued" | "running" | "done" | "failed";
  progress: Record<string, SourceProgress> | null;
  error: ApiErrorDetail | null;
}

export interface CollectedItem {
  item_id: string;
  source: string;
  url: string;
  published_at: string | null;
  text: string;
  language: string | null;
  metrics: Record<string, number> | null;
  region: string | null;
}

export interface GroundingItemsResponse {
  items: CollectedItem[];
  total: number;
}

export interface BaselineTheme {
  label: string;
  item_ids: string[];
  claim: string;
  citation_item_ids: string[];
}

export interface BaselineSummary {
  sentiment: {
    positive: number;
    neutral: number;
    negative: number;
  };
  themes: BaselineTheme[];
  key_entities: string[];
}

export interface BaselineReportResponse {
  report_id: string;
  status: "running" | "done";
  verified?: boolean;
  summary?: BaselineSummary;
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const url = `${API_BASE.replace(/\/$/, "")}${path}`;
  const res = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });

  if (!res.ok) {
    const rawText = await res.text();
    try {
      const parsed = JSON.parse(rawText) as Partial<ApiErrorEnvelope>;
      if (parsed?.error && typeof parsed.error.code === "string") {
        throw new ApiClientError(
          res.status,
          parsed.error.code,
          parsed.error.message ?? rawText,
        );
      }
    } catch (err) {
      if (err instanceof ApiClientError) {
        throw err;
      }
    }
    throw new ApiClientError(
      res.status,
      "INTERNAL",
      rawText || `HTTP ${res.status} ${res.statusText}`,
    );
  }

  return (await res.json()) as T;
}

export function launchGrounding(
  projectId: string,
  payload: GroundingLaunchRequest,
): Promise<{ job_id: string }> {
  return requestJson<{ job_id: string }>(`/projects/${projectId}/grounding`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getGroundingStatus(
  jobId: string,
): Promise<GroundingStatusResponse> {
  return requestJson<GroundingStatusResponse>(`/grounding/${jobId}`);
}

export function getGroundingItems(
  jobId: string,
  params?: { source?: string; offset?: number; limit?: number },
): Promise<GroundingItemsResponse> {
  const qs = new URLSearchParams();
  if (params?.source) qs.set("source", params.source);
  if (params?.offset !== undefined) qs.set("offset", String(params.offset));
  if (params?.limit !== undefined) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<GroundingItemsResponse>(`/grounding/${jobId}/items${suffix}`);
}

export function startAnalysis(jobId: string): Promise<{ report_id: string }> {
  return requestJson<{ report_id: string }>(`/grounding/${jobId}/analyze`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export function getBaselineReport(
  reportId: string,
): Promise<BaselineReportResponse> {
  return requestJson<BaselineReportResponse>(`/reports/baseline/${reportId}`);
}
