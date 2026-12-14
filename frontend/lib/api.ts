// Types mirror the JSON the FastAPI server returns (see ai_power_social_news_platform/api/app.py).

// Mirrors the story_status enum in the database.
export type StoryStatus =
  | "collecting" | "collected" | "awaiting_selection" | "verifying" | "verified" | "rejected"
  | "writing" | "written" | "rendering" | "rendered" | "in_review" | "changes_requested"
  | "approved" | "publishing" | "published" | "failed" | "abandoned";

export type Selection = "pending" | "selected" | "rejected";

export interface Summary {
  spikes: number;
  spikes_open: number;
  awaiting_selection: number;
  oldest_waiting_since: string | null;
  in_progress: number;
  failed: number;
  published_today: number;
  post_reads_24h: number;
  spend_24h: number; // X API dollars spent in 24 h (Trends + post reads)
  daily_budget_usd: number;
  last_success: string | null;
  pending: boolean;
  trends_interval_minutes: number | null; // null: the .env default (30)
}

export interface TrendPoint { at: string; tweet_count: number | null; rank: number }

export interface Trend {
  id: number;
  trend_name: string;
  score: number;
  signals: {
    new_entry?: boolean;
    rank_jump?: number;
    growth_ratio?: number | null;
    rising_streak?: number;
    snapshots_in_window?: number;
  };
  triggered_at: string;
  story_id: number | null;
  history: TrendPoint[];
}

export interface Decided {
  id: number;
  trend_name: string;
  kind: "open_story" | "ignore_trend";
  reason_tag: string | null;
  decided_at: string;
  story_id: number | null;
  story_status: StoryStatus | null;
  picked: number | null;
}

export interface Story {
  id: number;
  title: string;
  topic_key: string;
  origin: "trend" | "manual";
  status: StoryStatus;
  opened_at: string;
  updated_at: string;
  query: string | null;
  collected_at: string | null;
  returned: number | null;
  kept: number;
  picked: number;
  skipped: number;
  reads: number;    // billed post reads for this story, all searches together
  read_cap: number;
}

export interface Protagonist {
  name: string;
  posts: number;          // how many collected posts mention it
  handle: string | null;  // X username to search
  handle_source: "mention" | "author" | "guess" | "none";
  search: "queued" | "running" | "succeeded" | "failed" | "dead" | null;
  error: string | null;
}

export interface Protagonists { candidates: Protagonist[]; reads: number; read_cap: number; cost_reads: number }

export interface Post {
  x_post_id: string;
  rank: number;
  engagement: number;
  score: number | null;   // engagement per hour with decay; null for posts collected before scoring existed
  flags: ("bot" | "promo")[];
  source: "search" | "referenced" | "protagonist";
  selection: Selection;
  text: string;
  metrics: { like_count?: number; reply_count?: number; retweet_count?: number; quote_count?: number; impression_count?: number };
  created_at: string | null;
  username: string | null;
  display_name: string | null;
  verified: boolean;
  has_media: boolean;
  reason_tag: string | null;
}

export interface BoardRow {
  id: number;
  title: string;
  status: StoryStatus;
  updated_at: string;
  stage: string | null;
  run_status: string | null;
  attempt: number | null;
  error: string | null;
}

export type RunStatus = "queued" | "running" | "succeeded" | "failed" | "dead";

export interface StageRun {
  id: number;
  status: RunStatus;
  attempt: number;
  error: string | null;
  last_error: string | null; // the newest failed attempt's error (a retry row has none of its own)
  run_after: string;
  started_at: string | null;
  finished_at: string | null;
  model: string | null;
}

export type Verdict = "supported" | "refuted" | "not_enough_info";

export interface EvidenceItem {
  url: string;
  canonical_url: string;
  publisher: string | null;
  published_at: string | null;
  stance: "supports" | "refutes" | "context";
  quote: string | null;
  source_check: "fetched" | "x_post" | "search_result";
}

export interface CheckedClaim {
  id: number;
  text: string;
  kind: "attributed" | "factual";
  verdict: Verdict;
  rationale: string;
  x_post_ids: string[];
  evidence: EvidenceItem[];
  finished_at: string;
  model: string | null;
}

export interface Verification {
  run: StageRun | null;
  claims: CheckedClaim[];
  counts: Record<Verdict, number>;
  passes: boolean;
}

export interface EditShot {
  voiceover: string;
  visual: string;
  on_screen_text: string;
  transition: string;
  source_refs: string[];
  start_s: number;
  end_s: number;
}

export type AssetKind =
  | "x_photo" | "x_video" | "x_gif" | "x_post_card" | "page_shot" | "page_quote" | "quote_card" | "upload";

export interface Asset {
  id: number;
  kind: AssetKind;
  status: "ok" | "failed";
  error: string | null;
  x_post_id: string | null;
  source_url: string | null;
  attribution: string;
  description: string;
  quote: string | null;
  mime: string | null;
  bytes: number | null;
  width: number | null;
  height: number | null;
  duration_ms: number | null;
  created_by: string;
  created_at: string;
  file_url: string | null;
}

export interface Drafts {
  run: StageRun | null;
  created_at: string | null;
  model: string | null;
  verification_skipped: boolean;
  artifacts: {
    voiceover_script?: {
      content: {
        story_angle: string;
        voiceover_script: string;
        claim_source_map: { claim: string; source_refs: string[] }[];
      };
      input: { facts: { id: string; text: string; source_urls: string[] }[]; posts: { id: string; author: string | null; source_url: string | null }[] };
      metadata: { word_count: number; word_count_in_target: boolean };
    };
    social_post?: { text: string; source_refs: string[]; characters: number };
    edit_script?: { aspect: string; timing: string; shots: EditShot[] };
  };
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      ...init,
      cache: "no-store",
      headers: init?.body ? { "Content-Type": "application/json" } : undefined,
    });
  } catch {
    throw new ApiError(0, "Can’t reach the API. Is it running on port 8000?");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch { /* not JSON */ }
    if (res.status >= 500 && detail === "Internal Server Error") detail = "The API hit an error. Check its terminal window.";
    throw new ApiError(res.status, detail);
  }
  return (res.status === 204 ? undefined : await res.json()) as T;
}

/** A file goes up as the raw request body; the API stores it with the story's assets. */
async function upload(path: string, file: File): Promise<{ id: number | null; duplicate: boolean }> {
  let res: Response;
  try {
    res = await fetch(path, { method: "POST", body: file, headers: { "Content-Type": file.type || "application/octet-stream" } });
  } catch {
    throw new ApiError(0, "Can’t reach the API. Is it running on port 8000?");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch { /* not JSON */ }
    throw new ApiError(res.status, String(detail));
  }
  return res.json();
}

const post = <T,>(path: string, body?: unknown) =>
  request<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

export const api = {
  health: () => request<{ ok: boolean; reviewer: string }>("/api/health"),
  summary: () => request<Summary>("/api/summary"),
  trends: () => request<Trend[]>("/api/trends"),
  decided: () => request<Decided[]>("/api/trends/decided"),
  refresh: () => post<{ queued: boolean }>("/api/trends/refresh"),
  setTrendsInterval: (minutes: number) =>
    request<{ trends_interval_minutes: number }>("/api/settings/trends-interval", {
      method: "PUT",
      body: JSON.stringify({ minutes }),
    }),
  openTrend: (id: number) => post<{ story_id: number }>(`/api/trends/${id}/open`),
  ignoreTrend: (id: number, reason: string) => post<void>(`/api/trends/${id}/ignore`, { reason }),
  openKeyword: (keyword: string) => post<{ story_id: number }>("/api/stories", { keyword }),
  story: (id: number) => request<Story>(`/api/stories/${id}`),
  posts: (id: number) => request<Post[]>(`/api/stories/${id}/posts`),
  setSelection: (id: number, postId: string, selection: Selection, reason: string | null) =>
    request<void>(`/api/stories/${id}/posts/${postId}`, {
      method: "PUT",
      body: JSON.stringify({ selection, reason }),
    }),
  submit: (id: number, note: string) => post<void>(`/api/stories/${id}/submit-selection`, { note: note || null }),
  abandon: (id: number, note: string) => post<void>(`/api/stories/${id}/abandon`, { note: note || null }),
  board: () => request<BoardRow[]>("/api/board"),
  protagonists: (id: number) => request<Protagonists>(`/api/stories/${id}/protagonists`),
  searchProtagonist: (id: number, handle: string) => post<{ queued: boolean }>(`/api/stories/${id}/protagonists`, { handle }),
  verification: (id: number) => request<Verification>(`/api/stories/${id}/verification`),
  drafts: (id: number) => request<Drafts>(`/api/stories/${id}/drafts`),
  skipVerification: (id: number, note: string) => post<void>(`/api/stories/${id}/skip-verification`, { note: note || null }),
  continueWriting: (id: number) => post<void>(`/api/stories/${id}/continue-writing`, {}),
  retryVerification: (id: number) => post<void>(`/api/stories/${id}/retry-verification`),
  retryWriting: (id: number) => post<void>(`/api/stories/${id}/retry-writing`),
  requestChanges: (id: number, note: string) => post<void>(`/api/stories/${id}/request-changes`, { note: note || null }),
  assets: (id: number) => request<Asset[]>(`/api/stories/${id}/assets`),
  uploadAsset: (id: number, file: File) =>
    upload(`/api/stories/${id}/assets?filename=${encodeURIComponent(file.name)}`, file),
};
