"use client";

import { useEffect, useRef, useState } from "react";
import {
  api, type Asset, type AssetArea, type CheckedClaim, type Drafts, type EditShot, type StageRun, type Story, type Verdict,
  type Verification,
} from "@/lib/api";
import { AssetsCard, mmss } from "./AssetsCard";
import { STUDIO_STATUSES, StudioCard } from "./StudioCard";
import { DEMO } from "@/lib/demo";
import { ago, clock } from "@/lib/format";
import { usePoll } from "@/lib/usePoll";

/** Statuses after the picks: verification, writing and the drafts, with the person's actions. */
export const STAGE_STATUSES = [
  "verifying", "verified", "writing", "written", "changes_requested", "rendering", "rendered", "in_review", "approved",
  "publishing", "published", "failed",
];

const VERDICT: Record<Verdict, { label: string; color: string; bg: string }> = {
  supported: { label: "Supported", color: "var(--good, #137333)", bg: "var(--good-bg, #e6f4ea)" },
  refuted: { label: "Refuted", color: "var(--bad)", bg: "var(--bad-bg)" },
  not_enough_info: { label: "Not enough info", color: "var(--ink-2)", bg: "#f1f1f1" },
};
const CHECK_LABELS = { fetched: "page fetched", x_post: "the post itself", search_result: "found by Google Search; site blocked our fetch" };

export function StagePanel({ story, onChanged }: { story: Story; onChanged: () => void }) {
  const { data, error, reload } = usePoll<{ verification: Verification; drafts: Drafts; assets: AssetArea }>(async () => {
    const [verification, drafts, assets] = await Promise.all([
      api.verification(story.id), api.drafts(story.id), api.assets(story.id)]);
    return { verification, drafts, assets };
  }, 5_000, [story.id, story.status]);
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const section = useRef<HTMLElement>(null);
  const seen = useRef<string | null>(null);

  // Demo: each step's result appears further down the page, so bring the new step into view.
  useEffect(() => {
    if (!DEMO || !data) return;
    if (seen.current === null) {   // first load: leave the page where the visitor is
      seen.current = story.status;
      return;
    }
    if (seen.current === story.status) return;
    const step = section.current?.querySelector("[data-step]");
    if (!step) return;   // still loading; this runs again with the next poll
    seen.current = story.status;
    step.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [data, story.status]);

  async function act(kind: string, call: () => Promise<void>) {
    setBusy(kind);
    setProblem(null);
    try {
      await call();
      onChanged();
      reload();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  if (!data) return error ? <div className="banner" role="alert">{error}</div> : <div className="card empty">Loading…</div>;
  const { verification: v, drafts: d, assets: area } = data;
  const assets = area.items;
  const failedStage = story.status === "failed" ? lastDead(v.run, d.run) : null;
  const skip = () => act("skip", () => api.skipVerification(story.id, ""));
  const noPicks = area.picked === 0;
  const pickFirst = noPicks ? "Pick the assets for the video below first." : null;

  return (
    <section ref={section} aria-label="Verification and drafts" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {problem && <div className="banner" role="alert">{problem}</div>}

      {story.status === "verifying" && (
        <div className="card" style={{ padding: 20, display: "flex", flexDirection: "column", gap: 10 }}>
          <div className="stat-label">Web verification</div>
          <RunLine run={v.run} working="Gemini is searching the web and checking each claim…" />
          {v.run?.last_error?.includes("status=429") && (
            <p className="small" style={{ margin: 0, lineHeight: 1.6 }}>
              429 means the Gemini project has no quota for Google Search: enable billing for it in Google AI Studio
              (first 5,000 searches a month are free), or skip verification.
            </p>
          )}
          <div className="row">
            <button type="button" className="btn" disabled={busy !== null || noPicks} onClick={skip}>
              {busy === "skip" ? "Sending…" : "Skip verification, write from the posts →"}
            </button>
            <span className="hint">
              {pickFirst ?? "The draft then attributes every claim to its post. Recorded as your decision."}
            </span>
          </div>
        </div>
      )}

      {failedStage && (
        <div className="card" style={{ padding: 20, display: "flex", flexDirection: "column", gap: 10 }}>
          <div className="stat-label">{failedStage === "verify" ? "Verification stopped" : "Writing stopped"}</div>
          <RunLine run={failedStage === "verify" ? v.run : d.run} working="" />
          <div className="row">
            {failedStage === "verify" ? (
              <>
                <button type="button" className="btn btn-primary" disabled={busy !== null}
                        onClick={() => act("retry", () => api.retryVerification(story.id))}>Retry verification</button>
                <button type="button" className="btn" disabled={busy !== null || noPicks} onClick={skip}
                        title={pickFirst ?? undefined}>Skip verification, write →</button>
              </>
            ) : (
              <button type="button" className="btn btn-primary" disabled={busy !== null}
                      onClick={() => act("retry", () => api.retryWriting(story.id))}>Retry writing</button>
            )}
          </div>
        </div>
      )}

      {v.claims.length > 0 && (
        <ClaimsCard v={v} story={story} busy={busy} picked={area.picked}
                    onContinue={() => act("continue", () => api.continueWriting(story.id))} />
      )}

      {(story.status === "writing" || story.status === "changes_requested") && (
        <div className="banner info" role="status" data-step>
          <RunLine run={story.status === "writing" ? d.run : null}
                   working="The AI watches the picked videos it has not seen yet, then writes the voiceover, X post and edit script…" />
        </div>
      )}

      {story.status === "written" && d.artifacts.voiceover_script && (
        <div className="card" data-step style={{ padding: 20, display: "flex", flexDirection: "column", gap: 10,
                                       borderLeft: "4px solid var(--ink)" }}>
          <div className="stat-label">Script ready: your call</div>
          <p style={{ margin: 0, lineHeight: 1.6 }}>
            Read the X post, the voiceover and the edit script below, and check the assets the shots use.
            When it is right, confirm it and creation starts from exactly these drafts. If not, write a note at
            the bottom of the drafts and have it rewritten.
          </p>
          <div className="row">
            <button type="button" className="btn btn-primary" disabled={busy !== null}
                    onClick={() => act("create", () => api.startCreation(story.id, ""))}>
              {busy === "create" ? "Starting…" : "Confirm script, start creation →"}
            </button>
            <span className="hint">Recorded as your decision, with a fingerprint of each draft.</span>
          </div>
        </div>
      )}

      {STUDIO_STATUSES.includes(story.status) && (
        <StudioCard story={story} postText={d.artifacts.social_post?.text ?? null} onChanged={() => { onChanged(); reload(); }} />
      )}

      {d.artifacts.voiceover_script && (
        <DraftsCard d={d} assets={assets} canRewrite={story.status === "written" || story.status === "in_review"} busy={busy}
                    onRewrite={(note) => act("rewrite", () => api.requestChanges(story.id, note))} />
      )}

      <AssetsCard storyId={story.id} area={area} onChanged={reload} />
    </section>
  );
}

function lastDead(verify: StageRun | null, write: StageRun | null): "verify" | "write" | null {
  const dead = [verify && { stage: "verify" as const, run: verify }, write && { stage: "write" as const, run: write }]
    .filter((x): x is { stage: "verify" | "write"; run: StageRun } => !!x && x.run.status === "dead")
    .sort((a, b) => b.run.id - a.run.id);
  return dead[0]?.stage ?? null;
}

function RunLine({ run, working }: { run: StageRun | null; working: string }) {
  if (!run) return <span className="hint">Queued. If nothing happens, check that the writer worker is running.</span>;
  if (run.status === "queued" && run.attempt === 1) return <span className="hint">Queued. If it stays queued, start the writer worker.</span>;
  if (run.status === "running") return <span>{working} <span className="hint">started {ago(run.started_at)}</span></span>;
  if (run.status === "queued" || run.status === "failed") {
    return <span>Attempt {run.attempt - 1} failed; retrying at {clock(run.run_after)}.{" "}
      <span className="hint">{run.last_error}</span></span>;
  }
  if (run.status === "dead") return <span style={{ color: "var(--bad)" }}>Gave up after 4 attempts. <span className="hint">{run.last_error}</span></span>;
  return <span className="hint">Finished {ago(run.finished_at)}{run.model ? ` · ${run.model}` : ""}</span>;
}

function ClaimsCard({ v, story, busy, picked, onContinue }: {
  v: Verification; story: Story; busy: string | null; picked: number; onContinue: () => void;
}) {
  const stopped = story.status === "verified";
  return (
    <div className="card" style={{ padding: 20, display: "flex", flexDirection: "column", gap: 14 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div className="stat-label">Claims checked on the web</div>
        <span className="hint">
          {v.counts.supported} supported · {v.counts.refuted} refuted · {v.counts.not_enough_info} not enough info
          {v.claims[0]?.model ? ` · ${v.claims[0].model}` : ""}
        </span>
      </div>
      {stopped && (
        <div className={v.passes ? "banner info" : "banner"} role={v.passes ? "status" : "alert"} data-step
             style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <span>
            {v.passes
              ? "Verification passed. Next: pick the assets for the video below, then start writing."
              : <>Verification found a problem: {v.counts.refuted > 0 ? "a claim was refuted" : "most claims could not be verified"}.
                {" "}If you continue, only supported facts are written as fact; unconfirmed claims can still appear as what
                people online are saying, and refuted ones only with the correction.</>}
          </span>
          <div className="row">
            <button type="button" className="btn btn-primary" disabled={busy !== null || picked === 0} onClick={onContinue}>
              {busy === "continue" ? "Sending…" : picked ? `Write with the ${picked} picked asset${picked === 1 ? "" : "s"} →` : "Write →"}
            </button>
            <span className="hint">
              {picked ? "Recorded as your decision. Or abandon the story from the Pipeline page."
                : "Pick at least one asset below (“Use in the video”) first."}
            </span>
          </div>
        </div>
      )}
      {v.claims.map((c) => <ClaimRow key={c.id} c={c} />)}
    </div>
  );
}

function ClaimRow({ c }: { c: CheckedClaim }) {
  const tone = VERDICT[c.verdict];
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6, paddingTop: 12, borderTop: "1px solid var(--line-2)" }}>
      <div className="row" style={{ gap: 8, alignItems: "flex-start" }}>
        <span className="chip" style={{ color: tone.color, background: tone.bg, flexShrink: 0 }}>{tone.label}</span>
        <span style={{ fontWeight: 600 }}>{c.text}</span>
        <span className="hint" style={{ marginLeft: "auto", flexShrink: 0 }}>{c.kind === "attributed" ? "what was said" : "fact"}</span>
      </div>
      <p className="small" style={{ margin: 0, lineHeight: 1.6 }}>{c.rationale}</p>
      {c.evidence.length > 0 && (
        <ul style={{ margin: 0, paddingLeft: 18, display: "flex", flexDirection: "column", gap: 4 }}>
          {c.evidence.map((e, i) => (
            <li key={i} className="small" style={{ lineHeight: 1.5 }}>
              <a href={e.canonical_url} target="_blank" rel="noopener noreferrer">{e.publisher ?? hostOf(e.canonical_url)}</a>
              {e.publisher ? <span className="hint"> ({hostOf(e.canonical_url)})</span> : null}
              {e.published_at ? ` · ${e.published_at.slice(0, 10)}` : ""} · {e.stance} · <span className="hint">{CHECK_LABELS[e.source_check]}</span>
              {e.quote && e.source_check !== "x_post" ? <><br /><span className="hint">“{e.quote}”</span></> : null}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function DraftsCard({ d, assets, canRewrite, busy, onRewrite }: {
  d: Drafts; assets: Asset[]; canRewrite: boolean; busy: string | null; onRewrite: (note: string) => void;
}) {
  const vo = d.artifacts.voiceover_script!;
  const [note, setNote] = useState("");
  const byId = new Map(assets.map((a) => [`A${a.id}`, a]));
  const post = d.artifacts.social_post;
  const edit = d.artifacts.edit_script;
  const [copied, setCopied] = useState<string | null>(null);
  const copy = async (kind: string, text: string) => {
    await navigator.clipboard.writeText(text);
    setCopied(kind);
    setTimeout(() => setCopied(null), 1500);
  };

  return (
    <div className="card" style={{ padding: 20, display: "flex", flexDirection: "column", gap: 18 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div className="stat-label">Drafts</div>
        <span className="hint">Written {ago(d.created_at)}{d.model ? ` · ${d.model}` : ""}</span>
      </div>
      {d.verification_skipped && (
        <div className="banner info" role="status">Verification was skipped: every claim in these drafts comes from the picked posts.</div>
      )}

      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <div className="row" style={{ justifyContent: "space-between" }}>
          <b>X post</b>
          {post && (
            <span className="row" style={{ gap: 8 }}>
              <span className="hint">{post.characters}/280</span>
              <button type="button" className="btn btn-xs" onClick={() => copy("post", post.text)}>{copied === "post" ? "Copied" : "Copy"}</button>
            </span>
          )}
        </div>
        {post && <p style={{ margin: 0, whiteSpace: "pre-wrap", lineHeight: 1.6 }}>{post.text}</p>}
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <div className="row" style={{ justifyContent: "space-between" }}>
          <b>Voiceover</b>
          <span className="row" style={{ gap: 8 }}>
            <span className="hint" style={{ color: vo.metadata.word_count_in_target ? undefined : "var(--bad)" }}>
              {vo.metadata.word_count} words{vo.metadata.word_count_in_target ? "" : " · outside the 90–180 target (30–60 s)"}
            </span>
            <button type="button" className="btn btn-xs" onClick={() => copy("vo", vo.content.voiceover_script)}>{copied === "vo" ? "Copied" : "Copy"}</button>
          </span>
        </div>
        <p className="hint" style={{ margin: 0 }}>Angle: {vo.content.story_angle}</p>
        <p style={{ margin: 0, lineHeight: 1.7 }}>{vo.content.voiceover_script}</p>
      </div>

      {edit && (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <div className="row" style={{ justifyContent: "space-between" }}>
            <b>Video edit script</b>
            <span className="hint">{edit.aspect} · times {edit.timing}</span>
          </div>
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr><th>#</th><th>Time</th><th>Voiceover</th><th>Visual</th><th>On screen</th><th>Transition</th><th>Sources</th></tr>
              </thead>
              <tbody>
                {edit.shots.map((s, i) => (
                  <tr key={i}>
                    <td>{i + 1}</td>
                    <td style={{ whiteSpace: "nowrap" }}>{s.start_s.toFixed(1)}–{s.end_s.toFixed(1)}s</td>
                    <td>{s.voiceover}</td>
                    <td>{s.visual}</td>
                    <td>{s.on_screen_text}</td>
                    <td>{s.transition}</td>
                    <td><ShotRefs refs={s.source_refs} clip={s.clip} assets={byId} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {canRewrite && (
        <div style={{ display: "flex", flexDirection: "column", gap: 6, paddingTop: 12, borderTop: "1px solid var(--line-2)" }}>
          <b>Not right yet?</b>
          <textarea className="textarea" rows={2} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)}
                    placeholder="What to change, e.g. more of what people online suspected before launch; open on the video" />
          <div className="row">
            <button type="button" className="btn" disabled={busy !== null} onClick={() => onRewrite(note)}>
              {busy === "rewrite" ? "Sending…" : "Rewrite with this note →"}
            </button>
            <span className="hint">The writer gets your note and the assets you picked below. Recorded as your decision.</span>
          </div>
        </div>
      )}

      <details>
        <summary className="small" style={{ cursor: "pointer" }}>Claim & source map</summary>
        <ul className="small" style={{ lineHeight: 1.6 }}>
          {vo.content.claim_source_map.map((row, i) => (
            <li key={i}>{row.claim} <span className="hint">— {row.source_refs.map((r) => describeRef(r, vo.input)).join(", ")}</span></li>
          ))}
        </ul>
      </details>
    </div>
  );
}

function ShotRefs({ refs, clip, assets }: { refs: string[]; clip: EditShot["clip"]; assets: Map<string, Asset> }) {
  return (
    <span style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
      {refs.map((r) => {
        const a = assets.get(r);
        if (!a) return <span key={r} className="hint">{r}</span>;
        const thumb = a.mime?.startsWith("image/") ? a.file_url : null;
        const cut = clip && clip.asset === r ? clip : null;
        return (
          <span key={r} style={{ display: "inline-flex", flexDirection: "column", gap: 2 }}>
            <a href={`#asset-${a.id}`} title={a.description} className="chip"
               style={{ display: "inline-flex", alignItems: "center", gap: 4, textDecoration: "none" }}>
              {thumb && <img src={thumb} alt="" style={{ width: 28, height: 28, objectFit: "cover", borderRadius: 3 }} />}
              {r}{a.mime?.startsWith("video/") ? " ▶" : ""}
            </a>
            {cut && (
              <a className="small" href={`${a.file_url}#t=${cut.start_s},${cut.end_s}`} target="_blank" rel="noopener noreferrer"
                 title="Play these seconds of the video" style={{ whiteSpace: "nowrap" }}>
                {mmss(cut.start_s)}–{mmss(cut.end_s)}
              </a>
            )}
          </span>
        );
      })}
    </span>
  );
}

function describeRef(ref: string, input: NonNullable<Drafts["artifacts"]["voiceover_script"]>["input"]): string {
  const post = input.posts.find((p) => p.id === ref);
  if (post) return `${ref} ${post.author ? "@" + post.author : ""}`.trim();
  const fact = input.facts.find((f) => f.id === ref);
  if (fact) return `${ref} (${fact.source_urls.map(hostOf).join(", ")})`;
  return ref;
}

function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}
