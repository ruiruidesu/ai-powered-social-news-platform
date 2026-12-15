"use client";

import { useState } from "react";
import { api, type StageRun, type Story, type Studio } from "@/lib/api";
import { ago, clock } from "@/lib/format";
import { usePoll } from "@/lib/usePoll";

export const STUDIO_STATUSES = ["rendering", "rendered", "in_review", "approved", "publishing", "published"];

/** The video step (Dreamina in the editor's Edge) and publishing: progress, the video, the final decision. */
export function StudioCard({ story, postText, onChanged }: { story: Story; postText: string | null; onChanged: () => void }) {
  const { data, error, reload } = usePoll<Studio>(() => api.studio(story.id), 3_000, [story.id, story.status]);
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function act(kind: string, call: () => Promise<unknown>) {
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
  const { render, publish, video, publications } = data;
  const status = story.status;

  return (
    <div className="card" style={{ padding: 20, display: "flex", flexDirection: "column", gap: 12 }}>
      {problem && <div className="banner" role="alert">{problem}</div>}

      {status === "rendering" && (
        <>
          <div className="stat-label">Making the video in Dreamina</div>
          <RenderState run={render} busy={busy} onOpen={() => act("open", () => api.openDreamina(story.id))} />
          <div className="row">
            <button type="button" className="btn" disabled={busy !== null}
                    onClick={() => act("back", () => api.backToScript(story.id))}>
              {busy === "back" ? "Going back…" : "← Back to the script"}
            </button>
            <span className="hint">Stops waiting for Dreamina; the filled form stays in your Edge.</span>
          </div>
        </>
      )}

      {status === "rendered" && <div className="stat-label">Video saved. Moving to final review…</div>}

      {(status === "in_review" || status === "approved" || status === "publishing" || status === "published") && video && (
        <>
          <div className="stat-label">
            {status === "in_review" ? "Final review: watch the video, then decide" : "The video"}
          </div>
          <div style={{ display: "flex", gap: 20, flexWrap: "wrap", alignItems: "flex-start" }}>
            <video src={video.file_url} controls preload="metadata"
                   style={{ width: 270, aspectRatio: "9 / 16", background: "#000", borderRadius: 8 }} />
            <div style={{ flex: "1 1 280px", display: "flex", flexDirection: "column", gap: 8 }}>
              <div className="hint">
                Dreamina video · {video.duration_s ? `${Number(video.duration_s).toFixed(1)} s` : "length unknown"} · saved {ago(video.created_at)}
              </div>
              {postText && (
                <>
                  <div className="stat-label" style={{ marginTop: 4 }}>X post</div>
                  <p style={{ margin: 0, whiteSpace: "pre-wrap", lineHeight: 1.5 }}>{postText}</p>
                  <div className="hint">Then up to 3 replies, each linking one source that supports a verified claim.</div>
                </>
              )}
              {status === "in_review" && (
                <>
                  <div className="banner" role="status">
                    Check the text in every screenshot: Dreamina redraws its references and can change words or numbers.
                  </div>
                  <div className="row" style={{ flexWrap: "wrap" }}>
                    <button type="button" className="btn btn-primary" disabled={busy !== null}
                            onClick={() => {
                              if (window.confirm("Post this video and text to X from your Edge window? It will be public.")) {
                                void act("approve", () => api.approvePublish(story.id, ""));
                              }
                            }}>
                      {busy === "approve" ? "Approving…" : "Approve and publish to X →"}
                    </button>
                    <button type="button" className="btn" disabled={busy !== null}
                            onClick={() => act("again", () => api.renderAgain(story.id))}>
                      {busy === "again" ? "Starting…" : "Make the video again"}
                    </button>
                  </div>
                  <span className="hint">To change the script instead, use “Rewrite with this note” in the drafts below.</span>
                </>
              )}
              {(status === "approved" || status === "publishing") && <PublishState run={publish} />}
              {status === "published" && (
                <div className="banner info" role="status">
                  Published.{" "}
                  {publications.filter((p) => p.url).map((p) => (
                    <a key={p.position} href={p.url!} target="_blank" rel="noreferrer">Open the post on X ↗</a>
                  ))}
                  {publications.length > 1 && <span className="hint"> · {publications.length - 1} source replies</span>}
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}

function RenderState({ run, busy, onOpen }: { run: StageRun | null; busy: string | null; onOpen: () => void }) {
  if (!run || (run.status === "queued" && run.attempt === 1)) {
    return <p style={{ margin: 0 }}>Queued. The writer process fills the Dreamina form in your Edge; if this stays queued, start the writer worker.</p>;
  }
  if (run.status === "queued" || run.status === "failed") {
    return <div className="banner" role="alert">Attempt {run.attempt - 1} failed: {run.last_error}. Trying again at {clock(run.run_after)}.</div>;
  }
  if (run.status === "dead") return <div className="banner" role="alert">The video step gave up: {run.last_error ?? run.error}</div>;
  if (run.status === "succeeded") return <p style={{ margin: 0 }}>Done.</p>;
  const p = run.progress;
  const many = (p?.parts ?? 1) > 1;
  const part = many ? `Part ${p?.part} of ${p?.parts}: ` : "";
  const partsNote = many && (
    <span className="hint">
      The script runs longer than one Dreamina video (30 s), so it is made as {p?.parts} videos, cut between shots, and joined.
      {" "}{p?.parts_done ?? 0} of {p?.parts} done.
    </span>
  );
  if (p?.phase === "joining") return <p style={{ margin: 0 }}>Joining the {p.parts} parts into one video…</p>;
  if (!p || p.phase === "preparing") {
    return (
      <>
        <p style={{ margin: 0 }}>{part}Filling the Dreamina form in your Edge: uploading the picked assets and writing the prompt… <span className="hint">started {ago(run.started_at)}</span></p>
        {partsNote}
      </>
    );
  }
  if (p.phase === "ready") {
    return (
      <>
        <div className="banner info" role="status" style={{ lineHeight: 1.6 }}>
          <strong>{part}All assets are ready in Dreamina.</strong> {p.references?.length ?? 0} references uploaded
          ({p.references?.join(", ")}), the prompt is written shot by shot
          {p.settings ? `, ${p.settings.model} · ${p.settings.ratio} ${p.settings.resolution} · ${p.settings.duration_s}s` : ""}.
          {" "}Generating costs <strong>{p.cost ?? "?"} credits</strong>.
        </div>
        <div className="row">
          <button type="button" className="btn btn-primary" disabled={busy !== null} onClick={onOpen}>
            {busy === "open" ? "Opening…" : "Open Dreamina in my Edge →"}
          </button>
          <span className="hint">Check the form there and click Generate. This page follows the progress and shows the video when it is done.</span>
        </div>
        {partsNote}
        {p.prompt && (
          <details>
            <summary className="hint">The prompt</summary>
            <pre style={{ whiteSpace: "pre-wrap", fontSize: 12 }}>{p.prompt}</pre>
          </details>
        )}
      </>
    );
  }
  if (p.phase === "generating") {
    const pct = p.percent ?? 0;
    return (
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <span>{part}Dreamina is generating… {p.percent != null ? `${pct}%` : ""}</span>
        <div style={{ height: 8, background: "#eee", borderRadius: 4, overflow: "hidden" }}>
          <div style={{ width: `${pct}%`, height: "100%", background: "var(--accent, #1a73e8)" }} />
        </div>
        <span className="hint">A 30-second draft takes about 5 minutes. You can leave this page.</span>
        {partsNote}
      </div>
    );
  }
  return <p style={{ margin: 0 }}>{part}Saving the video…</p>;
}

function PublishState({ run }: { run: StageRun | null }) {
  if (!run || run.status === "queued" && run.attempt === 1) return <span>Approved. Publishing to X from your Edge shortly…</span>;
  if (run.status === "running") return <span>Posting to X in your Edge… <span className="hint">started {ago(run.started_at)}</span></span>;
  if (run.status === "dead") return <div className="banner" role="alert">Publishing gave up: {run.last_error ?? run.error}</div>;
  if (run.status === "queued" || run.status === "failed") {
    return <div className="banner" role="alert">Attempt {run.attempt - 1} failed: {run.last_error}. Trying again at {clock(run.run_after)}.</div>;
  }
  return <span>Done.</span>;
}
