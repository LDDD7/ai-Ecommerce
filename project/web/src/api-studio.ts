/** Studio（内容生产）的接口封装。分析域的接口仍在 api.ts。 */

const BASE = "";

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  // FormData 的 Content-Type 必须让浏览器自己带 boundary，手写会解析失败
  const isForm = typeof FormData !== "undefined" && init?.body instanceof FormData;
  if (init?.body && !isForm) headers["Content-Type"] = "application/json";
  const res = await fetch(BASE + url, { credentials: "same-origin", ...init, headers: { ...headers, ...(init?.headers || {}) } });
  const text = await res.text();
  let payload: unknown = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = { message: text };
    }
  }
  if (!res.ok) {
    const detail = (payload as { detail?: unknown })?.detail;
    const message =
      typeof detail === "string"
        ? detail
        : (detail as { message?: string })?.message ||
          (payload as { message?: string })?.message ||
          `请求失败（${res.status}）`;
    const error = new Error(message) as Error & { status?: number; detail?: unknown };
    error.status = res.status;
    error.detail = detail;
    throw error;
  }
  return payload as T;
}

export type StudioHealth = {
  status: string;
  phase: string;
  ready: Record<string, boolean>;
  counts: Record<string, number>;
};

export type Brief = {
  brief_id: string;
  sku_id: string;
  goal: string;
  channel: string;
  style: string;
  size: number;
  constraints: { must_fix?: string[]; [key: string]: unknown };
  status: string;
  created_at: string;
};

export type Asset = {
  asset_id: string;
  brief_id: string;
  kind: "image" | "copy";
  path: string;
  prompt: string;
  model: string;
  meta: {
    draft?: CopyDraft;
    measured?: Record<string, unknown>;
    plan?: Record<string, unknown>;
  };
  status: string;
  created_at: string;
};

export type CopyDraft = {
  title: string;
  bullets: string[];
  description: string;
  keywords: string[];
  source: string;
  notes?: string[];
};

export type ComplianceCheck = {
  code: string;
  level: "fail" | "warn";
  text: string;
  where: string;
};

export type ComplianceReport = {
  verdict: "pass" | "warn" | "fail";
  score: number;
  checks: ComplianceCheck[];
  blockers: string[];
  counts: { fail: number; warn: number };
};

export type Listing = {
  listing_id: string;
  brief_id: string;
  sku_id: string;
  asset_id: string;
  title: string;
  bullets: string[];
  description: string;
  keywords: string[];
  price: number | null;
  category: string;
  stock: number;
  compliance: ComplianceReport;
  status: string;
  created_at: string;
};

export const getStudioHealth = () => requestJson<StudioHealth>("/api/studio/health");

export const listBriefs = (limit = 20) =>
  requestJson<{ items: Brief[]; count: number }>(`/api/studio/briefs?limit=${limit}`);

export const createBrief = (body: {
  sku_id: string;
  goal: string;
  style?: string;
  channel?: string;
  constraints?: Record<string, unknown>;
}) => requestJson<{ brief_id: string }>("/api/studio/briefs", { method: "POST", body: JSON.stringify(body) });

export const runBrief = (briefId: string) =>
  requestJson<{ brief: Brief; asset: Asset; verdict: string; score: number }>(
    `/api/studio/briefs/${briefId}/run`,
    { method: "POST" },
  );

export const listAssets = (briefId: string) =>
  requestJson<{ items: Asset[]; count: number }>(`/api/studio/assets?brief_id=${encodeURIComponent(briefId)}`);

export const copyBrief = (briefId: string, assetId = "") =>
  requestJson<{ copy: CopyDraft; asset: Asset }>(`/api/studio/briefs/${briefId}/copy`, {
    method: "POST",
    body: JSON.stringify({ asset_id: assetId, use_llm: null }),
  });

export const acceptAsset = (assetId: string, reason = "") =>
  requestJson<{ action: { action_id: string; type: string } }>(`/api/studio/assets/${assetId}/accept`, {
    method: "POST",
    body: JSON.stringify({ reason }),
  });

export const createListing = (
  briefId: string,
  body: {
    asset_id?: string;
    price?: number | null;
    stock?: number;
    title?: string;
    description?: string;
    bullets?: string[];
  },
) => requestJson<{ listing: Listing; compliance: ComplianceReport }>(`/api/studio/briefs/${briefId}/listings`, {
  method: "POST",
  body: JSON.stringify(body),
});

export const listListings = (limit = 50, offset = 0) =>
  requestJson<{ items: Listing[]; count: number; total: number; offset: number; has_more: boolean }>(
    `/api/studio/listings?limit=${limit}&offset=${offset}`,
  );

export const patchListing = (listingId: string, status: "draft" | "ready" | "exported") =>
  requestJson<Listing>(`/api/studio/listings/${listingId}`, {
    method: "PATCH",
    body: JSON.stringify({ status }),
  });

export const listingCsvUrl = (listingId: string) => `/api/studio/listings/${listingId}/export.csv`;

export const assetFileUrl = (assetId: string) => `/api/studio/assets/${assetId}/file`;

// ---------------------------------------------------------------- 知识库（P3）

export type KbDoc = {
  doc_id: string;
  title: string;
  source_type: string;
  source_ref: string;
  size_bytes: number;
  status: string;
  meta: Record<string, unknown>;
  created_at: string;
  chunks?: number;
  chunk_count?: number;
  created?: boolean;
};

export type KbChunk = { chunk_id: string; ordinal: number; text: string; tokens: number };

export type KbCitation = {
  index: number;
  doc_id: string;
  doc_title: string;
  chunk_id: string;
  ordinal: number;
  quote: string;
  score: number;
};

export type KbAnswer = {
  status: "answered" | "not_found";
  question: string;
  answer: string | null;
  citations: KbCitation[];
  source: "rules" | "llm";
  terms: string[];
  evidence_ids: string[];
  note: string;
};

export const getKbDocs = (limit = 50, offset = 0) =>
  requestJson<{
    items: KbDoc[];
    count: number;
    total: number;
    offset: number;
    has_more: boolean;
    stats: { docs: number; chunks: number; chars: number };
  }>(`/api/studio/kb/docs?limit=${limit}&offset=${offset}`);

export const getKbDoc = (docId: string) =>
  requestJson<KbDoc & { chunks: KbChunk[] }>(`/api/studio/kb/docs/${docId}`);

export const uploadKbDoc = (file: File, title = "") => {
  const form = new FormData();
  form.append("file", file);
  if (title.trim()) form.append("title", title.trim());
  return requestJson<KbDoc>("/api/studio/kb/docs", { method: "POST", body: form });
};

export const ingestKbUrl = (url: string, title = "") =>
  requestJson<KbDoc>("/api/studio/kb/url", { method: "POST", body: JSON.stringify({ url, title }) });

export const deleteKbDoc = (docId: string) =>
  requestJson<{ deleted: string }>(`/api/studio/kb/docs/${docId}`, { method: "DELETE" });

export const askKb = (question: string, evidenceIds: string[] = []) =>
  requestJson<KbAnswer>("/api/studio/kb/ask", {
    method: "POST",
    body: JSON.stringify({ question, evidence_ids: evidenceIds }),
  });
