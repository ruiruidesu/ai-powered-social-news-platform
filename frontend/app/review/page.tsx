"use client";

import Link from "next/link";
import { api, type BoardRow, type StoryStatus } from "@/lib/api";
import { ago } from "@/lib/format";
import { usePoll } from "@/lib/usePoll";

/** Everything waiting on the person, in the order the pipeline reaches it. */
const STEPS: { status: StoryStatus; title: string; action: string }[] = [
  { status: "verified", title: "Pick assets, then write", action: "Pick the assets for the video and start writing." },
  { status: "written", title: "Confirm the script", action: "Read the X post, voiceover and edit script; confirm to start the video." },
  { status: "rendering", title: "Make the video in Dreamina", action: "When the form is ready, check it in your Edge and click Generate." },
  { status: "in_review", title: "Final review", action: "Watch the video and the X post, then publish or ask for changes." },
];

export default function ReviewPage() {
  const { data, error } = usePoll(api.board, 5_000);
  const waiting = data?.filter((r) => STEPS.some((s) => s.status === r.status)) ?? [];

  return (
    <div className="page">
      <header>
        <div className="eyebrow">REVIEW</div>
        <h1 className="title">Waiting on you</h1>
        <p className="sub">Stories that stop for your decision. Open one to act on it; stories still being collected or picked are on Today.</p>
      </header>
      {error && <div className="banner" role="alert">{error}</div>}
      {!data ? (
        <div className="card empty">Loading…</div>
      ) : waiting.length === 0 ? (
        <div className="card empty">Nothing is waiting on you right now.</div>
      ) : (
        STEPS.map((step) => {
          const rows = waiting.filter((r) => r.status === step.status);
          if (rows.length === 0) return null;
          return (
            <section key={step.status} style={{ marginTop: 20 }} aria-label={step.title}>
              <div className="stat-label" style={{ marginBottom: 8 }}>{step.title} · {rows.length}</div>
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {rows.map((r) => <Row key={r.id} row={r} action={step.action} />)}
              </div>
            </section>
          );
        })
      )}
    </div>
  );
}

function Row({ row: r, action }: { row: BoardRow; action: string }) {
  const waitingOnWorker = r.status === "rendering" && r.run_status !== "running";
  return (
    <Link href={`/stories/${r.id}`} className="card job" style={{ display: "flex", justifyContent: "space-between", gap: 16, alignItems: "center" }}>
      <div>
        <div style={{ fontWeight: 700, fontSize: 15 }}>{r.title}</div>
        <div className="small">
          {waitingOnWorker ? "The writer process is preparing the Dreamina form." : action}
          {r.run_status === "failed" && r.error ? <span style={{ color: "var(--warn)" }}> · last try failed: {r.error}</span> : null}
        </div>
      </div>
      <div className="small" style={{ whiteSpace: "nowrap" }}>Updated {ago(r.updated_at)} →</div>
    </Link>
  );
}
