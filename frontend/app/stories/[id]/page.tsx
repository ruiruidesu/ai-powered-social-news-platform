"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { api, type Post, type Protagonists, type Selection, type Story } from "@/lib/api";
import { STATUS_LABELS, ago, clock, compact, label, statusTone } from "@/lib/format";
import { DEMO } from "@/lib/demo";
import { usePoll } from "@/lib/usePoll";
import { RunHistory } from "./RunHistory";
import { STAGE_STATUSES, StagePanel } from "./StagePanel";

const SELECT_REASONS = ["on_scene", "local_outlet", "official_source", "eyewitness", "other"];
const SKIP_REASONS = ["venting", "duplicate", "nothing_new", "suspicious_media", "off_topic", "other"];
const FIRST_PAGE = 10;
const SOURCE_LABELS: Record<Post["source"], string | null> = {
  search: null,
  referenced: "Quoted or replied to by the posts found",
  protagonist: "From a protagonist search",
};
const FLAG_LABELS: Record<Post["flags"][number], string> = { bot: "Bot account", promo: "Looks like promotion" };

export default function PickPostsPage() {
  const router = useRouter();
  const id = Number(useParams<{ id: string }>().id);
  const { data, error, reload, setData } = usePoll<{ story: Story; posts: Post[]; who: Protagonists | null }>(async () => {
    const story = await api.story(id);
    if (story.status === "collecting") return { story, posts: [], who: null };
    const [posts, who] = await Promise.all([api.posts(id), api.protagonists(id)]);
    return { story, posts, who };
  }, 5_000, [id]);
  const [showAll, setShowAll] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [confirmAbandon, setConfirmAbandon] = useState(false);

  if (!data) {
    return <div className="page">{error ? <div className="banner" role="alert">{error}</div> : <div className="card empty">Loading…</div>}</div>;
  }
  const { story, posts, who } = data;
  const editable = story.status === "awaiting_selection";
  const picked = posts.filter((p) => p.selection === "selected");
  const skipped = posts.filter((p) => p.selection === "rejected").length;
  const undecided = posts.length - picked.length - skipped;
  const topFivePicked = picked.filter((p) => p.rank <= 5).length;
  const visible = showAll ? posts : posts.slice(0, FIRST_PAGE);

  async function choose(post: Post, selection: Selection, reason: string | null) {
    setBusy(post.x_post_id);
    setProblem(null);
    try {
      await api.setSelection(id, post.x_post_id, selection, reason);
      setData((d) => d && {
        ...d,
        posts: d.posts.map((p) => (p.x_post_id === post.x_post_id ? { ...p, selection, reason_tag: reason } : p)),
      });
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
      reload();
    } finally {
      setBusy(null);
    }
  }

  async function searchWho(handle: string) {
    setBusy(`who-${handle}`);
    setProblem(null);
    try {
      await api.searchProtagonist(id, handle);
      reload();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  async function finish(kind: "submit" | "skip" | "abandon") {
    setBusy(kind);
    setProblem(null);
    try {
      if (kind === "abandon") {
        await api.abandon(id, note.trim());
        router.push("/");
        return;
      }
      await (kind === "submit" ? api.submit(id, note.trim()) : api.skipVerification(id, note.trim()));
      setBusy(null);
      reload();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
      setBusy(null);
    }
  }

  return (
    <div className="page" style={{ gap: 24 }}>
      <header style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        <div className="crumbs"><Link href="/">Today</Link> / {story.title}</div>
        <div className="row" style={{ gap: 14 }}>
          <h1 className="title" style={{ margin: 0 }}>{story.title}</h1>
          <span className={`status ${statusTone(story.status)}`}>{STATUS_LABELS[story.status]}</span>
        </div>
        {story.query ? (
          <p className="sub" style={{ fontSize: 14 }}>
            Last search <code>{story.query}</code> · {story.kept} candidates · {story.reads} of {story.read_cap} post reads used · updated {clock(story.collected_at)}
          </p>
        ) : (
          <p className="sub" style={{ fontSize: 14 }}>Opened {clock(story.opened_at)} · {story.origin === "manual" ? "from a keyword" : "from a trend"}</p>
        )}
      </header>

      {error && <div className="banner" role="alert">{error}</div>}
      {problem && <div className="banner" role="alert">{problem}</div>}
      {story.status === "collecting" && (
        <div className="banner info" role="status">Collecting posts from X… this page updates by itself. If it stays here, check that the collector is running.</div>
      )}
      {story.status === "failed" && story.picked === 0 && (
        <div className="banner" role="alert">This story failed. The run history below shows where and why.</div>
      )}
      {STAGE_STATUSES.includes(story.status) && story.picked > 0 && <StagePanel story={story} onChanged={reload} />}
      {!DEMO && <RunHistory id={id} failed={story.status === "failed"} />}
      {!editable && !["collecting", "failed"].includes(story.status) && (
        <div className="banner info" role="status">Picks are locked: this story is now “{STATUS_LABELS[story.status]}”.</div>
      )}

      {story.status !== "collecting" && (
        <div className="split">
          <section aria-label="Candidate posts" className="posts">
            <div className="row">
              <span className="pill">Candidates · {posts.length}</span>
              <span className="hint">Sorted by engagement per hour since posting, so what is taking off now comes first</span>
            </div>
            {posts.length === 0 && <div className="card empty">X returned no posts for this search.</div>}
            {visible.map((p) => (
              <PostCard key={p.x_post_id} post={p} editable={editable && !DEMO} busy={busy === p.x_post_id} onChoose={choose} />
            ))}
            {!showAll && posts.length > FIRST_PAGE && (
              <button type="button" className="card" onClick={() => setShowAll(true)}
                      style={{ height: 48, borderStyle: "dashed", borderColor: "#c8c8c8", fontSize: 14, color: "var(--ink-2)" }}>
                Show {posts.length - FIRST_PAGE} more
              </button>
            )}
          </section>

          <aside aria-label="Picked posts" className="card aside">
            {who && <WhoPanel who={who} editable={editable && !DEMO} busy={busy} onSearch={searchWho} />}
            <div>
              <div className="stat-label">Picked</div>
              <div className="stat-value" style={{ marginTop: 0 }}>
                {picked.length} <span style={{ fontSize: 16, fontWeight: 500, color: "var(--faint)" }}>/ {posts.length}</span>
              </div>
            </div>
            {picked.length > 0 && (
              <ul>
                {picked.map((p) => (
                  <li key={p.x_post_id}>
                    <span style={{ fontWeight: 700 }}>#{p.rank}</span>
                    <span>{p.display_name ?? p.username ?? "Unknown account"}{p.reason_tag ? ` · ${label(p.reason_tag)}` : ""}</span>
                  </li>
                ))}
              </ul>
            )}
            <div className="note-box">
              {skipped} skipped · {undecided} undecided
              {posts.length > 0 && <><br />You picked {topFivePicked} of the system’s top {Math.min(5, posts.length)}</>}
            </div>
            {editable && DEMO && (
              <div className="banner info" role="status">
                Demo: the picks are locked to the {picked.length} posts the editor really chose. Click
                “Send to verification →” to go on.
              </div>
            )}
            {editable && (
              <>
                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  <label htmlFor="note" style={{ fontSize: 13, fontWeight: 600 }}>Note for verification (optional)</label>
                  <textarea id="note" className="textarea" rows={3} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)}
                            placeholder="e.g. Check first whether anyone was hurt" />
                </div>
                <button type="button" className="btn btn-primary btn-block" disabled={picked.length === 0 || busy !== null}
                        onClick={() => finish("submit")}>
                  {busy === "submit" ? "Sending…" : "Send to verification →"}
                </button>
                <button type="button" className="btn btn-block" disabled={picked.length === 0 || busy !== null}
                        onClick={() => finish("skip")}>
                  {busy === "skip" ? "Sending…" : "Skip verification, write now"}
                </button>
                <p className="small" style={{ margin: 0, lineHeight: 1.6 }}>
                  Pick at least 1 post. Verification has Gemini search the web for each claim; only supported claims are
                  written as fact. Skipping writes straight from the posts and attributes every claim to them.
                </p>
                {confirmAbandon ? (
                  <div className="row">
                    <button type="button" className="btn" style={{ flex: 1, color: "var(--bad)", borderColor: "var(--bad)" }}
                            disabled={busy !== null} onClick={() => finish("abandon")}>Yes, abandon</button>
                    <button type="button" className="btn" style={{ flex: 1 }} onClick={() => setConfirmAbandon(false)}>Keep</button>
                  </div>
                ) : (
                  <button type="button" className="btn" disabled={busy !== null} onClick={() => setConfirmAbandon(true)}>Abandon this story</button>
                )}
              </>
            )}
          </aside>
        </div>
      )}
    </div>
  );
}

function PostCard({ post: p, editable, busy, onChoose }: {
  post: Post; editable: boolean; busy: boolean;
  onChoose: (post: Post, selection: Selection, reason: string | null) => void;
}) {
  const name = p.display_name ?? p.username ?? "Unknown account";
  const href = `https://x.com/${p.username ?? "i"}/status/${p.x_post_id}`;
  const m = p.metrics ?? {};

  if (p.selection === "rejected") {
    return (
      <article className="card post skipped">
        <div style={{ width: 52, flexShrink: 0, textAlign: "center" }} className="small"><b>#{p.rank}</b></div>
        <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: 4 }}>
          <div className="hint" style={{ fontSize: 14 }}>
            <b style={{ color: "var(--ink-2)" }}>{name}</b>{p.username ? ` @${p.username}` : ""} · {compact(m.like_count)} likes
          </div>
          <div className="oneline">{p.text}</div>
        </div>
        <span className="chip" style={{ background: "#fff", border: "1px solid var(--control)" }}>
          Skipped{p.reason_tag ? ` · ${label(p.reason_tag)}` : ""}
        </span>
        {editable && <button type="button" className="btn-text" disabled={busy} onClick={() => onChoose(p, "pending", null)}>Undo</button>}
      </article>
    );
  }

  const isPicked = p.selection === "selected";
  return (
    <article className={`card post ${isPicked ? "picked" : ""}`} aria-busy={busy}>
      <div className="post-side">
        <span className="small"><b>#{p.rank}</b></span>
        <input id={`p${p.x_post_id}`} type="checkbox" checked={isPicked} disabled={!editable || busy}
               onChange={(e) => onChoose(p, e.target.checked ? "selected" : "pending", null)} />
        <label htmlFor={`p${p.x_post_id}`}>Use</label>
      </div>
      <div className="post-body">
        <div className="author">
          <div className="avatar" aria-hidden="true">{name.charAt(0).toUpperCase()}</div>
          <span style={{ fontWeight: 700, fontSize: 15 }}>{name}</span>
          {p.verified && (
            <svg width="16" height="16" viewBox="0 0 16 16" role="img" aria-label="Verified account">
              <circle cx="8" cy="8" r="8" fill="#1D9BF0" />
              <path d="M4.5 8.2l2.2 2.2 4.8-4.8" fill="none" stroke="#FFFFFF" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          )}
          <span className="hint" style={{ fontSize: 14 }}>{p.username ? `@${p.username} · ` : ""}{ago(p.created_at)}</span>
          <a href={href} target="_blank" rel="noopener noreferrer" style={{ marginLeft: "auto", fontSize: 13 }}>View on X</a>
        </div>
        {(SOURCE_LABELS[p.source] || p.flags.length > 0) && (
          <div className="row" style={{ gap: 6 }}>
            {SOURCE_LABELS[p.source] && <span className="chip">{SOURCE_LABELS[p.source]}</span>}
            {p.flags.map((f) => (
              <span key={f} className="chip" style={{ background: "var(--bad-bg)", color: "var(--bad)" }}>{FLAG_LABELS[f]} · ranked down</span>
            ))}
          </div>
        )}
        <p className="post-text">{p.text}</p>
        {p.has_media && <div><span className="chip">Has media · open on X to view</span></div>}
        <div className="metrics">
          <span>{compact(m.reply_count ?? 0)} replies</span>
          <span>{compact(m.retweet_count ?? 0)} reposts</span>
          <span>{compact(m.like_count ?? 0)} likes</span>
          {m.impression_count !== undefined && <span>{compact(m.impression_count)} views</span>}
        </div>
        {editable ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <div className="reasons">
              <span className="small" style={{ width: 92 }}>{isPicked ? "Why" : "Use because"}</span>
              {SELECT_REASONS.map((r) => (
                <button key={r} type="button" disabled={busy} aria-pressed={isPicked && p.reason_tag === r}
                        className={`chip-btn ${isPicked && p.reason_tag === r ? "on" : ""}`}
                        onClick={() => onChoose(p, "selected", isPicked && p.reason_tag === r ? null : r)}>
                  {label(r)}
                </button>
              ))}
            </div>
            {!isPicked && (
              <div className="reasons">
                <span className="small" style={{ width: 92 }}>Skip because</span>
                {SKIP_REASONS.map((r) => (
                  <button key={r} type="button" disabled={busy} className="chip-btn skip" onClick={() => onChoose(p, "rejected", r)}>
                    {label(r)}
                  </button>
                ))}
              </div>
            )}
          </div>
        ) : isPicked && p.reason_tag ? (
          <div className="reasons"><span className="small">Why</span><span className="chip chip-dark">{label(p.reason_tag)}</span></div>
        ) : null}
      </div>
    </article>
  );
}

function WhoPanel({ who, editable, busy, onSearch }: {
  who: Protagonists; editable: boolean; busy: string | null; onSearch: (handle: string) => void;
}) {
  const left = who.read_cap - who.reads;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8, paddingBottom: 16, borderBottom: "1px solid var(--line-2)" }}>
      <div className="stat-label">Who is behind it</div>
      <p className="small" style={{ margin: 0, lineHeight: 1.6 }}>
        Names mentioned most in the posts found. Searching one fetches their own posts on this topic
        (about {who.cost_reads} post reads, ≈ ${(who.cost_reads * 0.005).toFixed(2)}). {left} reads left for this story.
      </p>
      {who.candidates.length === 0 && <span className="hint">No name comes up in 2 or more posts yet.</span>}
      {who.candidates.map((c) => {
        const state = c.search;
        const running = state === "queued" || state === "running";
        return (
          <div key={c.name} className="row" style={{ justifyContent: "space-between", gap: 8 }}>
            <span style={{ fontSize: 14 }}>
              <b>{c.name}</b> <span className="hint">· in {c.posts} posts</span>
            </span>
            {c.handle === null ? (
              <span className="hint">no X account guessed</span>
            ) : state === "succeeded" ? (
              <span className="chip">@{c.handle} searched</span>
            ) : (
              <button type="button" className="chip-btn" disabled={!editable || running || busy !== null || left < who.cost_reads}
                      title={state === "dead" || state === "failed" ? c.error ?? "" : c.handle_source === "guess" ? "Account name guessed from the text" : ""}
                      onClick={() => onSearch(c.handle!)}>
                {running ? `Searching @${c.handle}…` : state === "dead" || state === "failed" ? `Retry @${c.handle}` : `Search @${c.handle}`}
              </button>
            )}
          </div>
        );
      })}
    </div>
  );
}
