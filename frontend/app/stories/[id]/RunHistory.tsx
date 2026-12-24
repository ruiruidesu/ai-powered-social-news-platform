"use client";

import { useEffect, useState } from "react";
import { api, type RunAttempt, type RunCall, type RunJob, type StoryRuns } from "@/lib/api";
import { TOKEN_USES, agentName, clock, duration } from "@/lib/format";
import { usePoll } from "@/lib/usePoll";

/** What happened to this story, step by step: which agent failed, which call timed out or was refused,
 *  where the tokens went, and whether retrying helped. */
export function RunHistory({ id, failed }: { id: number; failed: boolean }) {
  const { data, error } = usePoll(() => api.runs(id), 10_000, [id]);
  const [choice, setChoice] = useState<boolean | null>(null); // null: open by itself when the story failed
  const [linked, setLinked] = useState(false);
  const open = choice ?? (failed || linked);

  useEffect(() => { // Monitoring links here as /stories/3#runs
    if (window.location.hash === "#runs") setLinked(true);
  }, []);
  const loaded = data !== null;
  useEffect(() => {
    if (linked && loaded) document.getElementById("runs")?.scrollIntoView({ block: "start" });
  }, [linked, loaded]);

  if (!data) return error ? <div className="banner" role="alert">Run history: {error}</div> : null;
  if (data.jobs.length === 0) return null;
  return (
    <section id="runs" className="card" aria-label="Run history" style={{ padding: 20, display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div>
          <div className="stat-label">Run history</div>
          <div className="small">{headline(data)}</div>
        </div>
        <button type="button" className="btn btn-xs" aria-expanded={open} onClick={() => setChoice(!open)}>
          {open ? "Hide" : "Show"}
        </button>
      </div>
      {open && (
        <>
          <Answers r={data} />
          <ol className="runs">{data.jobs.map((job, i) => <Job key={job.attempts[0]?.id ?? i} job={job} />)}</ol>
        </>
      )}
    </section>
  );
}

const attemptsOf = (r: StoryRuns) => r.jobs.flatMap((job) => job.attempts.map((attempt) => ({ job, attempt })));

function headline(r: StoryRuns): string {
  if (r.failure) {
    return r.failure.gave_up ? `${agentName(r.failure.stage)} gave up after ${r.failure.attempt} attempts`
      : `${agentName(r.failure.stage)} failed on attempt ${r.failure.attempt} and is trying again`;
  }
  const failures = attemptsOf(r).filter(({ attempt }) => attempt.status === "failed").length;
  return failures ? `${failures} failed ${failures === 1 ? "attempt" : "attempts"}, all resolved since` : "No failed attempts";
}

function Answers({ r }: { r: StoryRuns }) {
  const all = attemptsOf(r);
  const calls = all.flatMap(({ job, attempt }) => attempt.calls.map((call) => ({ job, attempt, call })));
  const unrecorded = all.some(({ attempt }) => !attempt.calls_recorded);
  const timeouts = calls.filter(({ call }) => call.timed_out);
  const refused = calls.filter(({ call }) => call.error && !call.timed_out);
  const retried = r.jobs.filter((j) => j.retried);
  const fixed = retried.filter((j) => j.outcome === "succeeded");
  const tokens = r.tokens.reduce((n, t) => n + t.tokens, 0);
  const nothing = (text: string) => (calls.length === 0 && unrecorded ? "Not recorded for this story" : text);
  const where = (x: { job: RunJob; attempt: RunAttempt; call: RunCall }) =>
    `${nameOf(x.call)}, ${agentName(x.job.stage)} attempt ${x.attempt.attempt}`;

  return (
    <dl className="answers">
      <dt>What failed</dt>
      <dd>{r.failure ? <><strong>{agentName(r.failure.stage)}</strong>, attempt {r.failure.attempt}: {r.failure.error}</> : "Nothing is failing now"}</dd>
      <dt>Timed out</dt>
      <dd>{timeouts.length === 0 ? nothing("No call") : (
        <ul>{timeouts.map((x, i) => <li key={i}>{where(x)}, after {duration(ms(x.call))}</li>)}</ul>)}</dd>
      <dt>Other tool errors</dt>
      <dd>{refused.length === 0 ? nothing("None") : (
        <ul>
          {refused.slice(-5).map((x, i) => <li key={i}>{where(x)}: {x.call.error}</li>)}
          {refused.length > 5 && <li className="small">and {refused.length - 5} earlier, listed below</li>}
        </ul>)}</dd>
      <dt>Most tokens</dt>
      <dd>{r.tokens.length === 0 ? nothing("None used") : (
        <><strong>{TOKEN_USES[r.tokens[0].operation] ?? r.tokens[0].operation}</strong>, {r.tokens[0].tokens.toLocaleString("en-US")} of{" "}
          {tokens.toLocaleString("en-US")} ({Math.round((r.tokens[0].tokens / tokens) * 100)}%)
          {r.tokens.length > 1 && <div className="small">{r.tokens.slice(1).map((t) =>
            `${TOKEN_USES[t.operation] ?? t.operation} ${t.tokens.toLocaleString("en-US")}`).join(" · ")}</div>}</>)}</dd>
      <dt>Did retrying help?</dt>
      <dd>{retried.length === 0 ? "No job was retried" : `${fixed.length} of ${retried.length} retried ${retried.length === 1 ? "job" : "jobs"} succeeded in the end`}</dd>
      {unrecorded && calls.length > 0 && <dd className="small" style={{ gridColumn: "1 / -1" }}>Some older attempts ran before calls and tokens were recorded, so they are not counted here.</dd>}
    </dl>
  );
}

const OUTCOME: Record<RunJob["outcome"], { text: string; tone: string }> = {
  succeeded: { text: "Succeeded", tone: "good" }, gave_up: { text: "Gave up", tone: "bad" },
  failed: { text: "Failed", tone: "bad" }, running: { text: "Running", tone: "info" }, queued: { text: "Queued", tone: "info" },
};

function Job({ job }: { job: RunJob }) {
  const o = OUTCOME[job.outcome];
  return (
    <li>
      <div className="row" style={{ gap: 10 }}>
        <strong>{agentName(job.stage)}</strong>
        <span className={`status ${o.tone}`}>{o.text}</span>
        <span className="small">{verdict(job)}</span>
      </div>
      {job.attempts.map((a) => <Attempt key={a.id} a={a} />)}
    </li>
  );
}

function verdict(job: RunJob): string {
  if (job.succeeded_later) return "Retrying did not help; it worked when run again later";
  if (job.outcome === "gave_up") return "Retrying did not help";
  if (job.outcome === "succeeded" && job.retried) return `Retrying fixed it on attempt ${job.attempts[job.attempts.length - 1].attempt}`;
  return "";
}

function Attempt({ a }: { a: RunAttempt }) {
  const facts = [
    a.status === "queued" ? `waiting to run at ${clock(a.run_after)}` : `started ${when(a.started_at)}`,
    a.duration_s !== null && `took ${duration(a.duration_s)}`,
    a.waited_s ? `${duration(a.waited_s)} of it waiting for Generate` : null,
    a.tokens !== null && `${a.tokens.toLocaleString("en-US")} tokens`,
  ].filter(Boolean);
  return (
    <div className="attempt">
      <div>Attempt {a.attempt}{a.status === "failed" ? <b style={{ color: "var(--bad)" }}> failed</b> : a.status === "succeeded" ? " succeeded" : ` ${a.status}`}
        <span className="small"> · {facts.join(" · ")}</span></div>
      {a.error && <div className="err">{a.error}</div>}
      {a.calls.length > 0 && <Calls calls={a.calls} />}
      {!a.calls_recorded && a.status !== "queued" && <div className="small">Calls were not recorded yet</div>}
    </div>
  );
}

/** Calls that worked, one line per kind; each failed call on its own line. */
function Calls({ calls }: { calls: RunCall[] }) {
  const kinds = new Map<string, RunCall[]>();
  for (const c of calls) {
    const key = nameOf(c);
    kinds.set(key, [...(kinds.get(key) ?? []), c]);
  }
  return (
    <ul className="calls">
      {[...kinds].flatMap(([name, all]) => {
        const ok = all.filter((c) => !c.error);
        const time = ok.every((c) => c.duration_ms !== null) ? ok.reduce((n, c) => n + (c.duration_ms ?? 0), 0) / 1000 : null;
        return [
          ok.length > 0 && <li key={name}>{name}: {ok.length === 1 ? "worked" : `${ok.length} worked`}
            {time !== null && <span className="small"> · {duration(time)}{ok.length > 1 ? " in all" : ""}</span>}</li>,
          ...all.filter((c) => c.error).map((c, i) => (
            <li key={`${name}-${i}`}>{name}: <b style={{ color: "var(--bad)" }}>{c.timed_out ? "timed out" : "failed"}</b>
              {c.duration_ms !== null && ` after ${duration(ms(c))}`}<span className="small"> · {c.error}</span></li>
          )),
        ];
      })}
    </ul>
  );
}

/** The tool, and what it was used for when the tool's name doesn't already say so. */
const nameOf = (c: RunCall) => (["fetch", "screenshot", "download", "publish"].includes(c.operation) ? c.tool
  : `${c.tool} (${(TOKEN_USES[c.operation] ?? c.operation).toLowerCase()})`);
const ms = (c: RunCall) => (c.duration_ms === null ? null : c.duration_ms / 1000);
const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString("en-US", {
  month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "—");
