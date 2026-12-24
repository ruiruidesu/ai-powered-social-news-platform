import type { StoryStatus } from "./api";

export function compact(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n >= 10_000_000 ? 0 : 1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(n >= 10_000 ? 0 : 1)}K`;
  return String(n);
}

export function clock(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
}

export function ago(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "";
  const minutes = Math.max(0, Math.round((now - new Date(iso).getTime()) / 60_000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return `${Math.floor(hours / 24)} d ago`;
}

export function waited(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "";
  const minutes = Math.max(0, Math.round((now - new Date(iso).getTime()) / 60_000));
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

/** Seconds as people read them: "8 s", "4 min", "2 h 5 min", "3 d 4 h". */
export function duration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 1) return "< 1 s";
  if (seconds < 90) return `${Math.round(seconds)} s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  if (minutes < 48 * 60) return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
  const hours = Math.round(minutes / 60);
  return `${Math.floor(hours / 24)} d ${hours % 24} h`;
}

export function percent(rate: number | null | undefined): string {
  if (rate === null || rate === undefined) return "—";
  const p = rate * 100;
  return `${p > 0 && p < 10 ? p.toFixed(1) : Math.round(p)}%`;
}

const AGENTS: Record<string, string> = {
  trends: "Trends pull",
  collect: "News Collector",
  expand: "News Collector: people search",
  verify: "Evidence Provider",
  assets: "Asset Collector",
  write: "Text Summarizer",
  render: "Video (Dreamina)",
  publish: "Post Creator",
  compliance: "Compliance check",
};

/** A job's stage as the agent that does it. */
export const agentName = (stage: string) => AGENTS[stage] ?? stage;

/** What a Gemini call was for (tool_calls.operation). */
export const TOKEN_USES: Record<string, string> = { verify: "Verifying claims", write: "Writing", "watch video": "Watching picked videos" };

export function today(): string {
  return new Date()
    .toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" })
    .toUpperCase();
}

export const REASON_LABELS: Record<string, string> = {
  on_scene: "On-scene footage",
  local_outlet: "Local outlet",
  official_source: "Official source",
  eyewitness: "Eyewitness",
  venting: "Venting",
  duplicate: "Duplicate",
  nothing_new: "Nothing new",
  suspicious_media: "Suspicious media",
  off_topic: "Off topic",
  not_news: "Not news",
  entertainment: "Entertainment",
  unclear: "Unclear topic",
  other: "Other",
};

export const label = (tag: string | null | undefined) => (tag ? REASON_LABELS[tag] ?? tag : "");

export const STATUS_LABELS: Record<StoryStatus, string> = {
  collecting: "Collecting posts",
  collected: "Collected",
  awaiting_selection: "Waiting for your picks",
  verifying: "Verifying",
  verified: "Verified: pick assets, then write",
  rejected: "Rejected",
  writing: "Writing",
  written: "Script ready: confirm it",
  rendering: "Making video",
  rendered: "Video made",
  in_review: "Final review",
  changes_requested: "Changes requested",
  approved: "Approved",
  publishing: "Publishing",
  published: "Published",
  failed: "Failed",
  abandoned: "Abandoned",
};

export type Tone = "neutral" | "info" | "good" | "bad" | "muted";

export function statusTone(status: StoryStatus): Tone {
  if (status === "awaiting_selection" || status === "in_review" || status === "verified" || status === "written") return "info";
  if (status === "published" || status === "approved") return "good";
  if (status === "failed") return "bad";
  if (status === "abandoned" || status === "rejected") return "muted";
  return "neutral";
}
