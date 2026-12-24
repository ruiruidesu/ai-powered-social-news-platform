"use client";

import Link from "next/link";
import { api, type BoardRow, type StoryStatus } from "@/lib/api";
import { ago } from "@/lib/format";
import { usePoll } from "@/lib/usePoll";

const LANES: { title: string; statuses: StoryStatus[]; agent: string }[] = [
  { title: "Collecting", statuses: ["collecting", "collected"], agent: "01 News Collector" },
  { title: "Your picks", statuses: ["awaiting_selection"], agent: "You" },
  { title: "Verifying", statuses: ["verifying"], agent: "02 Evidence Provider" },
  { title: "Writing & video", statuses: ["writing", "changes_requested", "rendering", "rendered"], agent: "03 / 04 Summarizers" },
  { title: "Your call", statuses: ["verified", "written", "in_review", "approved"], agent: "You" },
  { title: "Publishing", statuses: ["publishing", "published"], agent: "05 Post Creator" },
  { title: "Needs you", statuses: ["failed"], agent: "Failed jobs" },
];

const RUN_LABELS: Record<string, string> = {
  queued: "Queued", running: "Running", succeeded: "Done", failed: "Retrying", dead: "Stopped",
};

export default function PipelinePage() {
  const { data, error } = usePoll(api.board, 5_000);

  return (
    <div className="page">
      <header>
        <div className="eyebrow">PIPELINE</div>
        <h1 className="title">Where every story is</h1>
        <p className="sub">Each column is one step. Background workers move stories along; cards that need you link to the page where you act.</p>
      </header>
      {error && <div className="banner" role="alert">{error}</div>}
      {!data ? (
        <div className="card empty">Loading…</div>
      ) : (
        <div className="lanes">
          {LANES.map((lane) => {
            const rows = data.filter((r) => lane.statuses.includes(r.status));
            return (
              <section key={lane.title} className="lane" aria-label={lane.title}>
                <div className="lane-head"><span>{lane.title}</span><span className="small">{rows.length}</span></div>
                <div className="small" style={{ padding: "0 4px", marginTop: -6 }}>{lane.agent}</div>
                <div className="lane-body">
                  {rows.length === 0 ? <div className="small" style={{ padding: 8 }}>Empty</div> : rows.map((r) => <Job key={r.id} row={r} />)}
                </div>
              </section>
            );
          })}
        </div>
      )}
    </div>
  );
}

function Job({ row: r }: { row: BoardRow }) {
  const failed = r.status === "failed";
  const content = (
    <>
      <div style={{ fontWeight: 700, fontSize: 14 }}>{r.title}</div>
      {r.stage && (
        <div className="small">
          {r.stage} · {RUN_LABELS[r.run_status ?? ""] ?? r.run_status}
          {r.attempt && r.attempt > 1 && r.run_status !== "dead" ? ` · attempt ${r.attempt}` : ""}
        </div>
      )}
      {failed && <div className="small" style={{ color: "var(--bad)" }}>Failed 4 attempts, stopped{r.error ? `: ${r.error}` : ""}</div>}
      {!failed && r.run_status === "failed" && r.error && <div className="small" style={{ color: "var(--warn)" }}>{r.error}</div>}
      <div className="small">Updated {ago(r.updated_at)}</div>
    </>
  );
  return (
    <Link href={`/stories/${r.id}`} className={`card job ${failed ? "bad" : ""}`}>{content}</Link>
  );
}
