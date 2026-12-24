// Types mirror the JSON the FastAPI server returns (see ai_power_social_news_platform/api/app.py).

import { DEMO } from "./demo";
import { DEMO_LOCKED, demoAction, demoGet } from "./demoReplay";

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
  needs_review: number; // stories waiting on the person: assets to pick, script to confirm, Generate, final review
  published: number;
  published_today: number;
  post_reads_24h: number;
  spend_24h: number; // X API dollars spent in 24 h (Trends + post reads)
  daily_budget_usd: number;
  last_success: string | null;
  pending: boolean;
  trends_interval_minutes: number | null; // null: the .env default (30)
  trends_paused?: boolean; // automatic Trends pulls stopped from the Today page (absent in old demo data)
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

export interface PublishedRow {
  id: number;
  title: string;
  url: string | null;
  text: string;
  x_post_id: string | null;
  confirmed_at: string;
  replies: number;
  video_url: string | null;
  reviewer: string;
}

// Monitoring (db/metrics.py). A null rate or time means "no data", never zero.
export interface StageMetrics {
  stage: string;
  attempts: number;
  failed_attempts: number;
  failed_rate: number | null;
  jobs: number;              // finished: succeeded, or given up after 4 attempts
  jobs_succeeded: number;
  jobs_retried: number;
  retry_rate: number | null;
  timed: number;             // successful runs the times below are from
  median_s: number | null;
  slowest_s: number | null;
  x_usd: number;
  last_error: string | null;
  last_failed_at: string | null;
  last_failed_story: number | null;
}

export interface RunCall {
  tool: string;
  operation: string;
  error: string | null;       // null: it worked
  timed_out: boolean | null;  // null: recorded before timeouts were
  duration_ms: number | null;
  model: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  thinking_tokens: number | null;
  at: string;
}

export interface RunAttempt {
  id: number;
  attempt: number;
  status: "queued" | "running" | "succeeded" | "failed";
  run_after: string;
  started_at: string | null;
  finished_at: string | null;
  duration_s: number | null;
  waited_s: number | null;    // render: part of it spent waiting for the Generate click
  error: string | null;
  tokens: number | null;
  calls: RunCall[];
  calls_recorded: boolean;
}

export interface RunJob {
  stage: string;
  outcome: "queued" | "running" | "succeeded" | "failed" | "gave_up";
  retried: boolean;
  succeeded_later: boolean;   // gave up, but the same step worked when it was run again
  attempts: RunAttempt[];
}

export interface StoryRuns {
  jobs: RunJob[];
  failure: { stage: string; attempt: number; error: string | null; gave_up: boolean } | null;  // unresolved now
  tokens: { operation: string; tokens: number; calls: number }[];  // most first
  recording_since: string | null;
}

export interface QueueRow { stage: string; ready: number; later: number; running: number; ready_since: string | null }

export interface ToolMetrics {
  tool: string;
  calls: number;
  failures: number;
  timeouts: number;
  failure_rate: number | null;
  last_error: string | null;
  last_failed_at: string | null;
  last_failed_story: number | null;
}

export interface TokenMetrics {
  operation: string;
  model: string | null;
  calls: number;
  input_tokens: number | null;
  output_tokens: number | null;
  thinking_tokens: number | null;
}

export interface EndToEndStory {
  id: number;
  title: string;
  published_at: string;
  total_s: number;
  person_s: number;   // waiting for the editor's picks, confirmations and approval
  video_s: number;    // the video step, its Generate click included
  stopped_s: number;  // stopped after failing
  system_s: number;   // everything else
}

export interface Metrics {
  days: number;
  stages: StageMetrics[];
  jobs: { finished: number; succeeded: number; retried: number; success_rate: number | null; retry_rate: number | null };
  queue: QueueRow[];
  stories: { opened: number; published: number; failed: number; dropped: number; in_progress: number; success_rate: number | null };
  end_to_end: { median_s: number | null; median_person_s: number | null; stories: EndToEndStory[] };
  tools: ToolMetrics[];
  tokens: TokenMetrics[];
  x_usd: number;
  recording_since: string | null;  // first recorded external call; earlier ones were not counted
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
  progress?: RenderProgress | null;
}

/** What the video step is doing: filling Dreamina, waiting for the person's Generate, generating, saving. */
export interface RenderProgress {
  phase: "preparing" | "ready" | "generating" | "saving" | "joining" | "done"
    | "following" | "failed_in_dreamina" | "waiting_regenerate";
  part?: number; // a script over 30 s is made as several Dreamina videos, then joined
  parts?: number;
  parts_done?: number;
  cost?: string;
  percent?: number;
  references?: string[];
  settings?: { model: string; mode: string; ratio: string; resolution: string; duration_s: number };
  prompt?: string;
  workspace?: string;
  follow?: boolean; // back from final review: following a Regenerate clicked in Dreamina
  following?: { part: number; workspace: string; record: string };
  made?: MadePart[];
}

/** One finished part: the Dreamina session it was made in, and its length against the script's. */
export interface MadePart {
  part: number;
  workspace?: string | null;
  planned_s?: number;
  duration_s?: number | null;
}

export interface Studio {
  render: StageRun | null;
  publish: StageRun | null;
  video: {
    id: number; file_url: string; file_sha256: string; duration_s: string | null; created_at: string;
    progress: RenderProgress | null;
  } | null;
  publications: { position: number; text: string; status: string; x_post_id: string | null; url: string | null }[];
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
  /** The seconds of a video asset this shot uses (chosen by the AI from what it saw in the video). */
  clip: { asset: string; start_s: number; end_s: number } | null;
  start_s: number;
  end_s: number;
}

/** What the AI saw in a picked video, segment by segment. */
export interface VideoReview {
  sha256: string;
  model: string;
  summary: string;
  segments: { start_s: number; end_s: number; shows: string; speech: string | null }[];
}

export type AssetKind =
  | "x_photo" | "x_video" | "x_gif" | "x_post_card" | "page_shot" | "page_quote" | "upload";

export interface Asset {
  id: number;
  kind: AssetKind;
  status: "ok" | "failed";
  error: string | null;
  x_post_id: string | null;
  evidence_id: number | null;
  target_id: number | null;
  target_origin: AssetTarget["origin"] | null;
  target_kind: AssetTarget["kind"] | null;
  target_what: string | null;
  target_why: string | null;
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
  sha256: string | null;
  /** Picked by the editor for the video (off until picked). */
  selected: boolean;
  review: VideoReview | null;
  /** The verified claims this page was cited for (cited pages only). */
  claims: { text: string; verdict: string; stance: string | null }[];
}

/** A page listed for a screenshot: a link in a picked post, or one the verifier noted while searching. */
export interface AssetTarget {
  id: number;
  url: string;
  origin: "post_link" | "asset_plan";
  kind: "page" | "video" | "image" | "document";
  what: string;
  why: string | null;
  publisher: string | null;
  x_post_id: string | null;
}

export interface AssetArea {
  items: Asset[];
  targets: AssetTarget[];
  run: { status: string; run_after: string; started_at: string | null; finished_at: string | null } | null;
  collecting: boolean;
  picked: number;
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

/** The API answers 401 when a login is required: go to the login page and come back afterwards. */
function goToLogin(path: string) {
  if (typeof window === "undefined" || path.startsWith("/api/auth/") || window.location.pathname === "/login") return;
  const here = window.location.pathname + window.location.search;
  window.location.assign(`/login?next=${encodeURIComponent(here)}`);
}

export interface AuthStatus { auth_required: boolean; logged_in: boolean }

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  if (DEMO) return ((init?.method ?? "GET") === "GET" ? demoGet(path) : demoAction(path)) as Promise<T>;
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
  if (res.status === 401) goToLogin(path);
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
  if (DEMO) throw new ApiError(0, DEMO_LOCKED);
  let res: Response;
  try {
    res = await fetch(path, { method: "POST", body: file, headers: { "Content-Type": file.type || "application/octet-stream" } });
  } catch {
    throw new ApiError(0, "Can’t reach the API. Is it running on port 8000?");
  }
  if (res.status === 401) goToLogin(path);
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
  authStatus: () => (DEMO ? Promise.resolve<AuthStatus>({ auth_required: false, logged_in: true })
    : request<AuthStatus>("/api/auth/status")),
  login: (password: string) => post<void>("/api/auth/login", { password }),
  logout: () => post<void>("/api/auth/logout"),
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
  setTrendsPaused: (paused: boolean) =>
    request<{ trends_paused: boolean }>("/api/settings/trends-paused", {
      method: "PUT",
      body: JSON.stringify({ paused }),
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
  published: () => request<PublishedRow[]>("/api/published"),
  runs: (id: number) => request<StoryRuns>(`/api/stories/${id}/runs`),
  metrics: (days: number) => request<Metrics>(`/api/metrics?days=${days}`),
  protagonists: (id: number) => request<Protagonists>(`/api/stories/${id}/protagonists`),
  searchProtagonist: (id: number, handle: string) => post<{ queued: boolean }>(`/api/stories/${id}/protagonists`, { handle }),
  verification: (id: number) => request<Verification>(`/api/stories/${id}/verification`),
  drafts: (id: number) => request<Drafts>(`/api/stories/${id}/drafts`),
  skipVerification: (id: number, note: string) => post<void>(`/api/stories/${id}/skip-verification`, { note: note || null }),
  continueWriting: (id: number) => post<void>(`/api/stories/${id}/continue-writing`, {}),
  retryVerification: (id: number) => post<void>(`/api/stories/${id}/retry-verification`),
  retryWriting: (id: number) => post<void>(`/api/stories/${id}/retry-writing`),
  startCreation: (id: number, note: string) => post<void>(`/api/stories/${id}/start-creation`, { note: note || null }),
  backToScript: (id: number) => post<void>(`/api/stories/${id}/back-to-script`),
  studio: (id: number) => request<Studio>(`/api/stories/${id}/studio`),
  openDreamina: (id: number) => post<{ url: string }>(`/api/stories/${id}/open-dreamina`),
  approvePublish: (id: number, note: string) => post<void>(`/api/stories/${id}/approve-publish`, { note: note || null }),
  renderAgain: (id: number) => post<void>(`/api/stories/${id}/render-again`),
  keepPreviousVideo: (id: number) => post<void>(`/api/stories/${id}/keep-previous-video`),
  requestChanges: (id: number, note: string) => post<void>(`/api/stories/${id}/request-changes`, { note: note || null }),
  assets: (id: number) => request<AssetArea>(`/api/stories/${id}/assets`),
  collectAssets: (id: number) => post<{ queued: boolean }>(`/api/stories/${id}/collect-assets`),
  /** forAsset: the asset that could not be collected (e.g. a page behind a bot check) this file stands in for. */
  pickAsset: (id: number, assetId: number, selected: boolean) =>
    request<void>(`/api/stories/${id}/assets/${assetId}/selected`, { method: "PUT", body: JSON.stringify({ selected }) }),
  openInEdge: (id: number, assetId: number) => post<void>(`/api/stories/${id}/assets/${assetId}/open-in-edge`),
  capturePage: (id: number, assetId: number) =>
    post<{ filled: number[]; not_found: number[] }>(`/api/stories/${id}/assets/${assetId}/capture`),
  uploadAsset: (id: number, file: File, forAsset?: number) =>
    upload(`/api/stories/${id}/assets?filename=${encodeURIComponent(file.name)}`
           + (forAsset ? `&for_asset=${forAsset}` : ""), file),
};
