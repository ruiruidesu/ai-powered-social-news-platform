"use client";

import Link from "next/link";
import { useState } from "react";
import { api, type Metrics, type QueueRow, type StageMetrics } from "@/lib/api";
import { DEMO } from "@/lib/demo";
import { ago, compact, duration, percent, waited } from "@/lib/format";
import { usePoll } from "@/lib/usePoll";

const WINDOWS = [{ days: 1, label: "24 hours" }, { days: 7, label: "7 days" }, { days: 30, label: "30 days" }];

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
const agent = (stage: string) => AGENTS[stage] ?? stage;

const LATE_MS = 2 * 60_000; // workers look for jobs every 10 s; older than this, something is holding them up

export default function MonitoringPage() {
  return DEMO ? (
    <div className="page"><div className="card empty">Monitoring shows the live desk’s workers, so it is not part of the demo.</div></div>
  ) : <Monitoring />;
}

function Monitoring() {
  const [days, setDays] = useState(30);
  const { data, error } = usePoll(() => api.metrics(days), 15_000, [days]);

  return (
    <div className="page">
      <header>
        <div className="eyebrow">MONITORING</div>
        <h1 className="title">How the desk is running</h1>
        <p className="sub">Speed, failures and cost of each agent. A dash means there is no data yet, not zero.</p>
      </header>
      <div className="row" role="group" aria-label="Time range">
        {WINDOWS.map((w) => (
          <button key={w.days} type="button" className={`chip-btn ${days === w.days ? "on" : ""}`}
                  aria-pressed={days === w.days} onClick={() => setDays(w.days)}>{w.label}</button>
        ))}
      </div>
      {error && <div className="banner" role="alert">{error}</div>}
      {!data ? !error && <div className="card empty">Loading…</div> : <Report m={data} />}
    </div>
  );
}

function Report({ m }: { m: Metrics }) {
  const ready = m.queue.reduce((n, q) => n + q.ready, 0);
  const later = m.queue.reduce((n, q) => n + q.later, 0);
  const running = m.queue.reduce((n, q) => n + q.running, 0);
  const late = m.queue.filter(isLate);
  const tokens = m.tokens.reduce((n, t) => n + (t.input_tokens ?? 0) + (t.output_tokens ?? 0) + (t.thinking_tokens ?? 0), 0);
  const since = m.recording_since
    ? `Recorded since ${new Date(m.recording_since).toLocaleDateString("en-US", { month: "short", day: "numeric" })}.`
    : "Nothing recorded yet: counting starts with the next job.";

  return (
    <>
      <section className="stats" aria-label="Summary">
        <Stat label="Jobs that succeeded" value={percent(m.jobs.success_rate)}
              note={`${m.jobs.succeeded} of ${m.jobs.finished} finished jobs`} />
        <Stat label="Jobs that needed a retry" value={percent(m.jobs.retry_rate)}
              note={`${m.jobs.retried} of ${m.jobs.finished} finished jobs`} />
        <Stat label="Stories published" value={percent(m.stories.success_rate)}
              note={`${m.stories.published} published, ${m.stories.failed} failed, ${m.stories.in_progress} in progress, ${m.stories.dropped} dropped`} />
        <Stat label="Opened to posted" value={duration(m.end_to_end.median_s)}
              note={m.end_to_end.median_s === null ? "No story posted in this time"
                : `Median; ${duration(m.end_to_end.median_person_s)} of it waiting for you`} />
        <Stat label="Jobs waiting now" value={String(ready)} bad={late.length > 0}
              note={late.length > 0 ? `Held up: ${late.map((q) => agent(q.stage)).join(", ")}. Is that worker running?`
                : `${running} running, ${later} scheduled for later`} />
        <Stat label="Gemini tokens" value={m.tokens.length ? compact(tokens) : "—"}
              note={`X API: $${m.x_usd.toFixed(2)}`} />
      </section>

      <Agents stages={m.stages} queue={m.queue} />

      <section className="section">
        <div><h2 className="big" style={{ margin: 0 }}>External tools</h2>
          <div className="hint">Every call a job makes outside the desk. {since}</div></div>
        {m.tools.length === 0 ? <div className="card empty">No calls recorded in this time.</div> : (
          <div className="table-wrap"><table className="table fit">
            <thead><tr>
              <th scope="col">Tool</th><th scope="col">Calls</th><th scope="col">Failed</th>
              <th scope="col">Failure rate</th><th scope="col" style={{ width: "45%" }}>Last failure</th>
            </tr></thead>
            <tbody>{m.tools.map((t) => (
              <tr key={t.tool}>
                <th scope="row"><strong>{t.tool}</strong></th>
                <td className="num">{t.calls}</td>
                <td className="num">{t.failures}</td>
                <td className="num">{percent(t.failure_rate)}</td>
                <td><LastError text={t.last_error} at={t.last_failed_at} /></td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </section>

      <section className="section">
        <div><h2 className="big" style={{ margin: 0 }}>Gemini tokens</h2>
          <div className="hint">Rejected answers count too, because they are billed. {since}</div></div>
        {m.tokens.length === 0 ? <div className="card empty">No tokens recorded in this time.</div> : (
          <div className="table-wrap"><table className="table fit">
            <thead><tr>
              <th scope="col">Used for</th><th scope="col">Model</th><th scope="col">Calls</th>
              <th scope="col">Input</th><th scope="col">Output</th><th scope="col">Thinking</th>
            </tr></thead>
            <tbody>{m.tokens.map((t) => (
              <tr key={`${t.operation}-${t.model}`}>
                <th scope="row"><strong>{TOKEN_USES[t.operation] ?? t.operation}</strong></th>
                <td>{t.model ?? "—"}</td>
                <td className="num">{t.calls}</td>
                <td className="num">{count(t.input_tokens)}</td>
                <td className="num">{count(t.output_tokens)}</td>
                <td className="num">{count(t.thinking_tokens)}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </section>

      <section className="section">
        <div><h2 className="big" style={{ margin: 0 }}>Opened to posted, story by story</h2>
          <div className="hint">The video step includes the wait for your Generate click.</div></div>
        {m.end_to_end.stories.length === 0 ? <div className="card empty">No story was posted in this time.</div> : (
          <div className="table-wrap"><table className="table fit">
            <thead><tr>
              <th scope="col" style={{ width: "30%" }}>Story</th><th scope="col">Total</th><th scope="col">Waiting for you</th>
              <th scope="col">Video step</th><th scope="col">Other agents</th><th scope="col">Stopped after failing</th>
            </tr></thead>
            <tbody>{m.end_to_end.stories.map((s) => (
              <tr key={s.id}>
                <th scope="row"><Link href={`/stories/${s.id}`}><strong>{s.title}</strong></Link>
                  <div className="small">Posted {ago(s.published_at)}</div></th>
                <td className="num"><strong>{duration(s.total_s)}</strong></td>
                <td className="num">{duration(s.person_s)}</td>
                <td className="num">{duration(s.video_s)}</td>
                <td className="num">{duration(s.system_s)}</td>
                <td className="num">{s.stopped_s ? duration(s.stopped_s) : "None"}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </section>
    </>
  );
}

const TOKEN_USES: Record<string, string> = { verify: "Verifying claims", write: "Writing", "watch video": "Watching picked videos" };
const count = (n: number | null) => (n === null ? "—" : n.toLocaleString("en-US"));
const isLate = (q: QueueRow) => q.ready_since !== null && Date.now() - new Date(q.ready_since).getTime() > LATE_MS;

function Agents({ stages, queue }: { stages: StageMetrics[]; queue: QueueRow[] }) {
  const queued = new Map(queue.map((q) => [q.stage, q]));
  const idle = queue.filter((q) => !stages.some((s) => s.stage === q.stage)); // queued, but nothing finished in this time
  const longest = Math.max(...stages.map((s) => s.median_s ?? 0), 1);
  return (
    <section className="section">
      <div><h2 className="big" style={{ margin: 0 }}>Agents, slowest first</h2>
        <div className="hint">Time is per successful run. Video time leaves out the wait for your Generate click; videos made before that wait was recorded show a dash.</div></div>
      {stages.length + idle.length === 0 ? <div className="card empty">No agent ran in this time.</div> : (
        <div className="table-wrap"><table className="table fit">
          <thead><tr>
            <th scope="col" style={{ width: "19%" }}>Agent</th><th scope="col" style={{ width: "16%" }}>Median time</th>
            <th scope="col">Slowest</th><th scope="col">Failed attempts</th><th scope="col">Jobs retried</th>
            <th scope="col">Queue now</th><th scope="col" style={{ width: "26%" }}>Last failure</th>
          </tr></thead>
          <tbody>
            {stages.map((s) => (
              <tr key={s.stage}>
                <th scope="row"><strong>{agent(s.stage)}</strong></th>
                <td className="num">{duration(s.median_s)}
                  {s.median_s !== null && <div className="bar" aria-hidden="true" style={{ width: `${(s.median_s / longest) * 100}%` }} />}</td>
                <td className="num">{duration(s.slowest_s)}</td>
                <td className="num">{percent(s.failed_rate)}<div className="small">{s.failed_attempts} of {s.attempts}</div></td>
                <td className="num">{percent(s.retry_rate)}<div className="small">{s.jobs_retried} of {s.jobs}</div></td>
                <td><Queue q={queued.get(s.stage)} /></td>
                <td><LastError text={s.last_error} at={s.last_failed_at} /></td>
              </tr>
            ))}
            {idle.map((q) => (
              <tr key={q.stage}>
                <th scope="row"><strong>{agent(q.stage)}</strong></th>
                <td>—</td><td>—</td><td>—</td><td>—</td><td><Queue q={q} /></td><td>—</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      )}
    </section>
  );
}

function Queue({ q }: { q?: QueueRow }) {
  if (!q) return <span className="small">Empty</span>;
  const parts = [q.running && `${q.running} running`, q.ready && `${q.ready} waiting`, q.later && `${q.later} later`].filter(Boolean);
  return (
    <span className="num">{parts.join(", ")}
      {isLate(q) && <div className="small" style={{ color: "var(--bad)" }}>Waiting for {waited(q.ready_since)}</div>}</span>
  );
}

function LastError({ text, at }: { text: string | null; at: string | null }) {
  if (!text) return <span className="small">None</span>;
  return <div className="err">{text.length > 160 ? `${text.slice(0, 157)}…` : text}<div className="small">{ago(at)}</div></div>;
}

function Stat({ label, value, note, bad }: { label: string; value: string; note: string; bad?: boolean }) {
  return (
    <div className="card stat" style={{ flexBasis: 300 }}>
      <div className="stat-label">{label}</div>
      <div className="stat-value" style={{ fontSize: 36 }}>{value}</div>
      <div className={`stat-note ${bad ? "bad" : ""}`}>{note}</div>
    </div>
  );
}
