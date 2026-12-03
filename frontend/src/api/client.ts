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

export interface WorkspaceSummary {
  id: string;
  name: string;
  role: string;
  spend_cap_usd: number;
  created_at: string;
}

export interface ProjectCard {
  id: string;
  name: string;
  status: string;
  cost_to_date: number;
  confidence: "low" | "medium" | "high" | null;
}

export interface ProjectDetail {
  id: string;
  workspace_id: string;
  name: string;
  question: string;
  status: string;
  spend_cap_usd: number;
  cost_to_date: number;
  latest_seed_version: number | null;
  created_by: string | null;
  created_at: string;
}

export interface SeedUploadResponse {
  seed_id: string;
  version: number;
  preview_text: string;
}

export interface SimulationRunStatus {
  run_id: string;
  variant_id: string;
  variant_label: string;
  ensemble_index: number;
  status: "running" | "done" | "failed" | "checkpointed";
  current_round: number;
  total_rounds: number;
  early_stopped: boolean;
}

export interface SimulationStatusResponse {
  simulation_id: string;
  project_id: string;
  status: string;
  cost_to_date: number;
  runs: SimulationRunStatus[];
}

export interface RankedVariant {
  variant_id: string;
  label: string;
  direction: "support" | "oppose" | "neutral";
  support: number | null;
}

export interface ObjectionQuote {
  text: string;
  origin: "real" | "sim";
  ref: string;
  source?: string | null;
  published_at?: string | null;
  url?: string | null;
}

export interface VerdictObjection {
  theme: string;
  quotes: ObjectionQuote[];
}

export interface VerdictResponse {
  id: string;
  project_id: string;
  simulation_id: string;
  outcome: "verdict" | "no_consensus";
  agreement_score: number | null;
  confidence: "low" | "medium" | "high" | null;
  ranked_variants: RankedVariant[] | null;
  objections: VerdictObjection[] | null;
  risk_flags: string[] | null;
  report_markdown: string | null;
  created_at: string;
}

export interface ProjectCostsResponse {
  total: number;
  by_component: Record<string, number>;
  cap: number;
  remaining: number;
}

async function parseErrorResponse(res: Response): Promise<never> {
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
    await parseErrorResponse(res);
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

export function listWorkspaces(): Promise<WorkspaceSummary[]> {
  return requestJson<WorkspaceSummary[]>("/workspaces");
}

export function createWorkspace(name: string): Promise<WorkspaceSummary> {
  return requestJson<WorkspaceSummary>("/workspaces", {
    method: "POST",
    body: JSON.stringify({ name }),
  });
}

export function listProjects(workspaceId: string): Promise<ProjectCard[]> {
  return requestJson<ProjectCard[]>(`/workspaces/${workspaceId}/projects`);
}

export function createProject(
  workspaceId: string,
  payload: { name: string; question: string; spend_cap_usd: number },
): Promise<ProjectDetail> {
  return requestJson<ProjectDetail>(`/workspaces/${workspaceId}/projects`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getProject(projectId: string): Promise<ProjectDetail> {
  return requestJson<ProjectDetail>(`/projects/${projectId}`);
}

export async function uploadSeed(
  projectId: string,
  file: File,
): Promise<SeedUploadResponse> {
  const url = `${API_BASE.replace(/\/$/, "")}/projects/${projectId}/seed`;
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(url, {
    method: "POST",
    body: form,
  });
  if (!res.ok) {
    await parseErrorResponse(res);
  }
  return (await res.json()) as SeedUploadResponse;
}

export function launchSimulation(
  projectId: string,
  variants: Array<{ label: string; seed_patch_md: string }>,
): Promise<{ simulation_id: string }> {
  return requestJson<{ simulation_id: string }>(
    `/projects/${projectId}/simulations`,
    {
      method: "POST",
      body: JSON.stringify({ variants }),
    },
  );
}

export function getSimulationStatus(
  simulationId: string,
): Promise<SimulationStatusResponse> {
  return requestJson<SimulationStatusResponse>(`/simulations/${simulationId}`);
}

export function getProjectVerdict(
  projectId: string,
): Promise<VerdictResponse> {
  return requestJson<VerdictResponse>(`/projects/${projectId}/verdict`);
}

export function getProjectCosts(
  projectId: string,
): Promise<ProjectCostsResponse> {
  return requestJson<ProjectCostsResponse>(`/projects/${projectId}/costs`);
}
