// The interactive demo: replays the real stories in public/demo/data/ step by step, in the visitor's browser.
//
// Each story starts as a trend on Today. The step buttons the editor clicked in the real run move it on
// (Open & collect, Send to verification, Write with the picked assets, Confirm script, Generate in Dreamina,
// Approve and publish); the waits in between (collecting, verifying, writing, the video, posting) take a few
// seconds instead of minutes. What each step shows is the real data from that run, and every choice (posts,
// assets) is locked to what the editor actually picked. Progress is kept in localStorage until Restart.

import type {
  AssetArea, BoardRow, Decided, Drafts, PublishedRow, RenderProgress, StageRun, Story, StoryStatus, Studio, Summary,
  Trend, Verification,
} from "./api";
import { demoPath } from "./demo";

export const DEMO_LOCKED =
  "Locked in the demo: this shows what the editor really chose. Use the step button (the one with →) to move on.";

const KEY = "demo-replay-v1";
type Phase = StoryStatus | "spike";
interface Track { status: Phase; times: Partial<Record<Phase, number>>; generateAt?: number }
type State = Record<string, Track>;
interface ReplayStory { id: number; title: string; video: boolean; trend: Trend | null }

// How long each wait takes in the demo, and where it leads.
const WAITS: Partial<Record<Phase, [number, Phase]>> = {
  collecting: [3_000, "awaiting_selection"],
  verifying: [6_000, "verified"],
  writing: [7_000, "written"],
  publishing: [4_000, "published"],
};
const PREPARE_MS = 3_000;   // filling the Dreamina form
const GENERATE_MS = 9_000;  // per video; a script over 30 s is several
const JOIN_MS = 2_500;
const SAVE_MS = 2_000;
const BUSY: Phase[] = ["collecting", "verifying", "writing", "rendering", "publishing"];
const ORDER: Phase[] = ["spike", "collecting", "awaiting_selection", "verifying", "verified", "writing", "written",
  "rendering", "in_review", "publishing", "published"];

// ------------------------------------------------------------------ snapshot files (fetched once)

const files = new Map<string, Promise<unknown>>();
function snap<T>(route: string): Promise<T> {
  if (!files.has(route)) {
    files.set(route, fetch(demoPath(`/api/${route}`)).then((r) => {
      if (!r.ok) throw new Error(`Not in the demo snapshot: ${route}`);
      return r.json();
    }));
  }
  return files.get(route) as Promise<T>;
}
const replay = () => snap<{ stories: ReplayStory[] }>("replay").then((r) => r.stories);

// ------------------------------------------------------------------ progress in localStorage

function load(): State {
  try {
    return JSON.parse(localStorage.getItem(KEY) ?? "{}") as State;
  } catch {
    return {};
  }
}
function save(state: State) {
  localStorage.setItem(KEY, JSON.stringify(state));
}
export function restartDemo() {
  localStorage.removeItem(KEY);
}

const iso = (ms: number | undefined) => (ms ? new Date(ms).toISOString() : null);

/** Moves finished waits on to their next status, then returns the story's track. */
async function track(state: State, id: number, now: number): Promise<Track> {
  const t = state[id] ?? { status: "spike", times: {} };
  for (;;) {
    const wait = WAITS[t.status];
    const started = t.times[t.status] ?? now;
    if (wait && now - started >= wait[0]) {
      t.status = wait[1];
      t.times[t.status] = started + wait[0];
      continue;
    }
    if (t.status === "rendering") {
      const done = await renderDone(id, t);
      if (done && now >= done) {
        t.status = "in_review";
        t.times.in_review = done;
        continue;
      }
    }
    break;
  }
  state[id] = t;
  return t;
}

async function parts(id: number): Promise<number> {
  const studio = await snap<Studio>(`stories/${id}/studio`);
  return studio.render?.progress?.parts ?? 1;
}
async function renderDone(id: number, t: Track): Promise<number | null> {
  if (!t.generateAt) return null;
  const n = await parts(id);
  return t.generateAt + GENERATE_MS * n + (n > 1 ? JOIN_MS : 0) + SAVE_MS;
}

async function snapshotState(): Promise<{ state: State; stories: ReplayStory[]; tracks: Map<number, Track> }> {
  const stories = await replay();
  const state = load();
  const now = Date.now();
  const tracks = new Map<number, Track>();
  for (const s of stories) tracks.set(s.id, await track(state, s.id, now));
  save(state);
  return { state, stories, tracks };
}

// ------------------------------------------------------------------ reads

export async function demoGet(path: string): Promise<unknown> {
  const route = path.replace(/^\/api\//, "").split("?")[0];
  const { stories, tracks } = await snapshotState();
  const opened = stories.filter((s) => tracks.get(s.id)!.status !== "spike");

  switch (route) {
    case "health":
      return { ok: true, reviewer: "Demo" };
    case "summary":
      return summary(stories, tracks);
    case "trends":
      return stories.filter((s) => s.trend && tracks.get(s.id)!.status === "spike").map((s) => s.trend!)
        .sort((a, b) => b.score - a.score);
    case "trends/decided":
      return opened.filter((s) => s.trend).map((s): Decided => {
        const t = tracks.get(s.id)!;
        return { id: s.trend!.id, trend_name: s.trend!.trend_name, kind: "open_story", reason_tag: null,
                 decided_at: iso(t.times.collecting)!, story_id: s.id, story_status: t.status as StoryStatus, picked: null };
      });
    case "board":
      return Promise.all(opened.map(async (s) => board(s, tracks.get(s.id)!)))
        .then((rows) => rows.sort((a, b) => b.updated_at.localeCompare(a.updated_at)));
    case "published": {
      const rows = await snap<PublishedRow[]>("published");
      return rows.filter((r) => tracks.get(r.id)?.status === "published")
        .map((r) => ({ ...r, confirmed_at: iso(tracks.get(r.id)!.times.published)! }));
    }
  }

  const m = route.match(/^stories\/(\d+)(\/\w+)?$/);
  if (!m) return snap(route);
  const id = Number(m[1]);
  const story = stories.find((s) => s.id === id);
  if (!story) throw new Error("This story is not part of the demo. Start from Today.");
  const t = tracks.get(id)!;
  if (t.status === "spike") throw new Error(`“${story.title}” isn’t open yet: go to Today and click Open & collect on it.`);
  const at = (p: Phase) => ORDER.indexOf(t.status) >= ORDER.indexOf(p);
  switch (m[2] ?? "") {
    case "": {
      const s = await snap<Story>(`stories/${id}`);
      const collected = at("awaiting_selection");
      return { ...s, status: t.status, opened_at: iso(t.times.collecting), updated_at: iso(t.times[t.status]),
               collected_at: collected ? iso(t.times.awaiting_selection) : null, query: collected ? s.query : null };
    }
    case "/posts":
      return at("awaiting_selection") ? snap(`stories/${id}/posts`) : [];
    case "/verification": {
      if (at("verified")) return snap(`stories/${id}/verification`);
      const counts = { supported: 0, refuted: 0, not_enough_info: 0 };
      return { run: t.status === "verifying" ? running(t.times.verifying) : null, claims: [], counts, passes: false } satisfies Verification;
    }
    case "/drafts": {
      const d = await snap<Drafts>(`stories/${id}/drafts`);
      if (at("written")) return { ...d, created_at: iso(t.times.written) };
      return { ...d, run: t.status === "writing" ? running(t.times.writing) : null, created_at: null, artifacts: {} };
    }
    case "/assets": {
      const area = await snap<AssetArea>(`stories/${id}/assets`);
      if (at("verified")) return area;
      if (t.status !== "verifying") return { items: [], targets: [], run: null, collecting: false, picked: 0 } satisfies AssetArea;
      // While verification runs, the post media comes in first; the cited pages follow when it finishes.
      const items = area.items.filter((a) => a.kind.startsWith("x_")).map((a) => ({ ...a, selected: false }));
      return { ...area, items, targets: [], collecting: true, picked: 0 } satisfies AssetArea;
    }
    case "/studio":
      return studio(id, t);
  }
  return snap(route);
}

function running(since: number | undefined, progress?: RenderProgress): StageRun {
  return { id: 0, status: "running", attempt: 1, error: null, last_error: null, run_after: iso(since)!,
           started_at: iso(since), finished_at: null, model: null, progress: progress ?? null };
}

async function studio(id: number, t: Track): Promise<Studio> {
  const real = await snap<Studio>(`stories/${id}/studio`);
  const empty: Studio = { render: null, publish: null, video: null, publications: [] };
  if (t.status === "rendering") {
    const base = real.render?.progress ?? null;
    const n = base?.parts ?? 1;
    const now = Date.now();
    let progress: RenderProgress;
    if (now - (t.times.rendering ?? now) < PREPARE_MS) {
      progress = { ...base, phase: "preparing", part: 1, parts: n, parts_done: 0 };
    } else if (!t.generateAt) {
      progress = { ...base, phase: "ready", part: 1, parts: n, parts_done: 0 };
    } else {
      const g = now - t.generateAt;
      if (g < GENERATE_MS * n) {
        const part = Math.floor(g / GENERATE_MS) + 1;
        const percent = Math.round(((g % GENERATE_MS) / GENERATE_MS) * 100);
        progress = { ...base, phase: "generating", part, parts: n, parts_done: part - 1, percent };
      } else if (n > 1 && g < GENERATE_MS * n + JOIN_MS) {
        progress = { ...base, phase: "joining", part: n, parts: n, parts_done: n };
      } else {
        progress = { ...base, phase: "saving", part: n, parts: n, parts_done: n };
      }
    }
    return { ...empty, render: running(t.times.rendering, progress) };
  }
  if (!["in_review", "publishing", "published"].includes(t.status)) return empty;
  const video = real.video && { ...real.video, created_at: iso(t.times.in_review)! };
  if (t.status === "in_review") return { ...real, video, publish: null, publications: [] };
  if (t.status === "publishing") return { ...real, video, publish: running(t.times.publishing), publications: [] };
  return { ...real, video };
}

const STAGE: Partial<Record<Phase, [string, string]>> = {
  collecting: ["collect", "running"], awaiting_selection: ["collect", "succeeded"], verifying: ["verify", "running"],
  verified: ["verify", "succeeded"], writing: ["write", "running"], written: ["write", "succeeded"],
  rendering: ["render", "running"], in_review: ["render", "succeeded"], publishing: ["publish", "running"],
  published: ["publish", "succeeded"],
};
async function board(s: ReplayStory, t: Track): Promise<BoardRow> {
  const [stage, run] = STAGE[t.status] ?? [null, null];
  return { id: s.id, title: s.title, status: t.status as StoryStatus, updated_at: iso(t.times[t.status])!,
           stage, run_status: run, attempt: stage ? 1 : null, error: null };
}

async function summary(stories: ReplayStory[], tracks: Map<number, Track>): Promise<Summary> {
  const real = await snap<Summary>("summary");
  const count = (...phases: Phase[]) => stories.filter((s) => phases.includes(tracks.get(s.id)!.status)).length;
  const lastPull = stories.map((s) => s.trend?.triggered_at ?? "").sort().pop() || real.last_success;
  return {
    ...real,
    spikes: stories.length, spikes_open: count("spike"), awaiting_selection: count("awaiting_selection"),
    oldest_waiting_since: null, in_progress: count(...BUSY), failed: 0,
    needs_review: count("verified", "written", "in_review"), published: count("published"),
    published_today: count("published"), post_reads_24h: 0, spend_24h: 0, last_success: lastPull, pending: false,
  };
}

// ------------------------------------------------------------------ actions

const NOT_IN_DEMO: [RegExp, string][] = [
  [/^stories$/, "In the demo, open one of the topics in the list below."],
  [/^trends\/refresh$/, "The trends in the demo are the ones from the real run, so there is nothing new to pull."],
  [/^trends\/\d+\/ignore$/, "In the demo every topic goes on to a story: click Open & collect."],
  [/^stories\/\d+\/skip-verification$/, "In the real run the editor sent this story to verification: click “Send to verification →”."],
  [/^stories\/\d+\/abandon$/, "The editor kept this story in the real run. Click “Send to verification →” to go on."],
  [/^stories\/\d+\/request-changes$/, "The editor approved these drafts in the real run, so the demo can only go forward."],
];

/** The step buttons move the replay on; anything else says it is locked. */
export async function demoAction(path: string): Promise<unknown> {
  const route = path.replace(/^\/api\//, "").split("?")[0];
  for (const [re, why] of NOT_IN_DEMO) if (re.test(route)) throw new Error(why);
  const { state, stories, tracks } = await snapshotState();
  const now = Date.now();
  const move = (id: number, from: Phase, to: Phase) => {
    const t = tracks.get(id);
    if (!t || t.status !== from) return;   // a double click, or another tab already moved it
    t.status = to;
    t.times[to] = now;
    state[id] = t;
    save(state);
  };

  const open = route.match(/^trends\/(\d+)\/open$/);
  if (open) {
    const s = stories.find((x) => x.trend?.id === Number(open[1]));
    if (!s) throw new Error("This topic is not part of the demo.");
    move(s.id, "spike", "collecting");
    return { story_id: s.id };
  }
  const m = route.match(/^stories\/(\d+)\/([\w-]+)$/);
  if (!m) throw new Error(DEMO_LOCKED);
  const id = Number(m[1]);
  const story = stories.find((s) => s.id === id);
  switch (m[2]) {
    case "submit-selection":
      return move(id, "awaiting_selection", "verifying");
    case "continue-writing":
      return move(id, "verified", "writing");
    case "start-creation":
      if (story && !story.video) {
        throw new Error("This is where the real run stopped: the video step for this story gave up after 4 attempts "
          + "in Dreamina, so there is no video to show. The other stories go all the way to X.");
      }
      return move(id, "written", "rendering");
    case "open-dreamina": {
      // Stands in for the editor checking the form in Dreamina and clicking Generate there.
      const t = tracks.get(id);
      if (t?.status === "rendering" && !t.generateAt && now - (t.times.rendering ?? now) >= PREPARE_MS) {
        t.generateAt = now;
        save(state);
      }
      return { url: "" };
    }
    case "approve-publish":
      return move(id, "in_review", "publishing");
  }
  throw new Error(DEMO_LOCKED);
}
