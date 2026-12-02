import { ApiError } from "./api";

const BASE = "";

export type IngestField = {
  name: string;
  label: string;
  kind: string;
  required: boolean;
  aliases: string[];
};

export type IngestDataset = {
  name: string;
  label: string;
  note: string;
  fields: IngestField[];
};

export type IngestSchema = {
  datasets: IngestDataset[];
  capabilities: { dataset: string; label: string; metrics: string[] }[];
  accepts: string[];
  max_bytes: number;
};

export type QualityReport = {
  dataset: string;
  rows_total: number;
  rows_ok: number;
  rows_bad: number;
  error_samples: string[];
  duplicates: number;
  duplicate_rate: number;
  identity: { checked: number; failed: number; failure_rate: number };
  date_range: [string | null, string | null];
  gaps: number;
  verdict: "pass" | "warn" | "reject";
  reasons: string[];
  sample: Record<string, unknown>[];
};

export type TemplateSuggestion = {
  template_id: string;
  name: string;
  dataset: string;
  score: number;
  matched: string[];
};

export type TemplateItem = {
  template_id: string;
  name: string;
  dataset: string;
  mapping: Record<string, string>;
  headers: string[];
  created_by: string | null;
  created_at: string;
  updated_at: string;
};

export type IngestPreview = {
  token: string;
  dataset: string;
  dataset_label: string;
  filename: string;
  headers: string[];
  header_row: number;
  row_count: number;
  mapping: Record<string, string>;
  detection: {
    dataset: string;
    columns: { column: string; field: string | null; label: string | null; kind: string | null; confidence: number; reason: string }[];
    missing: string[];
    meta: Record<string, unknown>;
  } | null;
  templates: TemplateSuggestion[];
  template_used: { template_id: string; name: string } | null;
  report: QualityReport;
  preview_rows: Record<string, unknown>[];
};

export type IngestRun = {
  run_id: string;
  dataset: string;
  filename: string;
  rows_total: number;
  rows_written: number;
  inserted: number;
  updated: number;
  changed: number;
  unchanged: number;
  status: "active" | "undone" | string;
  verdict: string;
  created_at: string;
};

export type IngestCapabilities = {
  tables: Record<string, number>;
  available: string[];
  missing: string[];
  missing_metrics: string[];
};

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, init);
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
      else if (body.detail) detail = JSON.stringify(body.detail);
    } catch {
      /* 响应不是 JSON：保留状态码 */
    }
    throw new ApiError(detail, response.status);
  }
  return (await response.json()) as T;
}

export function getIngestSchema(): Promise<IngestSchema> {
  return json<IngestSchema>("/api/ingest/schema");
}

export function getIngestCapabilities(): Promise<IngestCapabilities> {
  return json<IngestCapabilities>("/api/ingest/capabilities");
}

export function getIngestRuns(): Promise<{ items: IngestRun[]; count: number }> {
  return json<{ items: IngestRun[]; count: number }>("/api/ingest/runs");
}

export type PreviewResult = { ok: true; data: IngestPreview } | { ok: false; message: string };

export async function previewIngest(
  file: File,
  dataset: string | null,
  mapping: Record<string, string> | null,
  templateId: string | null = null,
): Promise<PreviewResult> {
  const form = new FormData();
  form.append("file", file, file.name);
  if (dataset) form.append("dataset", dataset);
  if (mapping && Object.keys(mapping).length) form.append("mapping", JSON.stringify(mapping));
  if (templateId) form.append("template_id", templateId);
  try {
    const data = await json<IngestPreview>("/api/ingest/preview", { method: "POST", body: form });
    return { ok: true, data };
  } catch (err) {
    return { ok: false, message: err instanceof Error ? err.message : String(err) };
  }
}

export type CommitDiff = {
  dataset: string;
  rows: number;
  inserted: number;
  updated: number;
  unchanged: number;
  changed_count: number;
  samples: {
    key: string;
    changes: { field: string; before: unknown; after: unknown }[];
  }[];
};

export type CommitResult = {
  run_id: string;
  dataset: string;
  dataset_label: string;
  written: number;
  inserted: number;
  updated: number;
  unchanged: number;
  changed_count: number;
  samples: CommitDiff["samples"];
  undoable: boolean;
  skipped: number;
  backup: string;
  capabilities: IngestCapabilities;
};

export class CommitConflict extends Error {
  readonly diff: CommitDiff;

  constructor(diff: CommitDiff) {
    super(`有 ${diff.updated} 行会覆盖已有数据`);
    this.name = "CommitConflict";
    this.diff = diff;
  }
}

export async function commitIngest(token: string, allowWarn = true, confirmChanges = false): Promise<CommitResult> {
  const response = await fetch(`${BASE}/api/ingest/commit`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ token, allow_warn: allowWarn, confirm_changes: confirmChanges }),
  });
  if (response.status === 409) {
    const body = (await response.json()) as { detail?: { code?: string; diff?: CommitDiff } };
    if (body.detail?.code === "changes_need_confirm" && body.detail.diff) {
      throw new CommitConflict(body.detail.diff);
    }
  }
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
      else if (body.detail) detail = JSON.stringify(body.detail);
    } catch {
      /* 保留状态码 */
    }
    throw new ApiError(detail, response.status);
  }
  return (await response.json()) as CommitResult;
}

export type UndoResult = {
  run_id: string;
  dataset: string;
  deleted: number;
  restored: number;
  capabilities: IngestCapabilities;
};

export type HealthDataset = {
  key: string;
  label: string;
  table: string;
  rows: number;
  exists: boolean;
  span: { start: string; end: string; days: number } | null;
  gap_days: number;
  gap_samples: string[][];
  stale_days: number | null;
  last_run: { run_id: string; file: string; verdict: string; at: string; status: string } | null;
  status: "ok" | "warn" | "empty";
  problems: string[];
  metrics: string[];
};

export type RootCauseReadiness = {
  code: string;
  name: string;
  needs: string[];
  ready: boolean;
  missing: string[];
};

export type IngestHealth = {
  score: number;
  grade: "A" | "B" | "C" | "D";
  datasets: HealthDataset[];
  metrics: { ready: string[]; missing: string[]; ready_count: number; total: number };
  root_causes: RootCauseReadiness[];
  promo_days: number;
  worst_stale_days: number | null;
  notes: string[];
  thresholds: Record<string, unknown>;
};

export function getIngestHealth(): Promise<IngestHealth> {
  return json<IngestHealth>("/api/ingest/health");
}

export function undoIngest(runId: string): Promise<UndoResult> {
  return json<UndoResult>("/api/ingest/undo", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ run_id: runId }),
  });
}

export function getTemplates(dataset?: string | null): Promise<{ items: TemplateItem[]; count: number }> {
  const query = dataset ? `?dataset=${encodeURIComponent(dataset)}` : "";
  return json<{ items: TemplateItem[]; count: number }>(`/api/ingest/templates${query}`);
}

export function saveTemplate(payload: {
  name: string;
  dataset: string;
  mapping: Record<string, string>;
  headers: string[];
}): Promise<TemplateItem & { created: boolean }> {
  return json<TemplateItem & { created: boolean }>("/api/ingest/templates", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function deleteTemplate(templateId: string): Promise<{ deleted: string }> {
  return json<{ deleted: string }>(`/api/ingest/templates/${encodeURIComponent(templateId)}`, {
    method: "DELETE",
  });
}

// ---------- 平台直连（L2：配置驱动，不写代码） ----------

export type ProfileVar = { name: string; label: string; required?: boolean; value?: string; hint?: string };
export type ProfileSecret = { name: string; label: string; configured: boolean; masked: string };
export type IngestProfile = {
  id: string;
  label: string;
  base_url: string;
  vars: ProfileVar[];
  secrets: ProfileSecret[];
  datasets: string[];
  ready: boolean;
  missing: string[];
  note?: string;
};

export type PullResult = {
  profile: string;
  profile_label: string;
  dataset: string;
  since: string | null;
  until: string | null;
  fetched: number;
  rows: number;
  dropped: number;
  errors: string[];
  pages: number;
  requests: number;
  stopped: string;
  elapsed_ms: number;
  dry_run: boolean;
  sample: Record<string, unknown>[];
  committed?: boolean;
  reason?: string;
  run?: {
    run_id: string;
    inserted: number;
    updated: number;
    unchanged: number;
    verdict: string;
    rows_written: number;
  };
};

export function getProfiles(): Promise<{ items: IngestProfile[]; count: number }> {
  return json<{ items: IngestProfile[]; count: number }>("/api/ingest/profiles");
}

export function saveProfileConfig(
  profileId: string,
  payload: { vars?: Record<string, string>; secrets?: Record<string, string> },
): Promise<IngestProfile> {
  return json<IngestProfile>(`/api/ingest/profiles/${encodeURIComponent(profileId)}/config`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function pullRemote(payload: {
  profile_id: string;
  dataset: string;
  vars?: Record<string, string>;
  since?: string;
  until?: string;
  dry_run: boolean;
  max_pages?: number;
}): Promise<PullResult> {
  return json<PullResult>("/api/ingest/pull", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
}
