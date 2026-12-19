"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import Sparkline from "@/components/Sparkline";
import { api, type Decided, type Summary, type Trend } from "@/lib/api";
import { STATUS_LABELS, ago, clock, compact, label, statusTone, today, waited } from "@/lib/format";
import { usePoll } from "@/lib/usePoll";

const IGNORE_REASONS = ["not_news", "entertainment", "unclear", "duplicate", "other"];
// Must match TRENDS_INTERVALS in ai_power_social_news_platform/db/reviewer.py.
const TRENDS_INTERVALS = [{ minutes: 15, text: "15 min" }, { minutes: 30, text: "30 min" }, { minutes: 60, text: "1 h" }];
const TRENDS_PULL_USD = 0.01; // X API price per Trends request (README)

interface TodayData { summary: Summary; trends: Trend[]; decided: Decided[] }

export default function TodayPage() {
  const router = useRouter();
  const { data, error, reload } = usePoll<TodayData>(async () => {
    const [summary, trends, decided] = await Promise.all([api.summary(), api.trends(), api.decided()]);
    return { summary, trends, decided };
  }, 15_000);
  const [keyword, setKeyword] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<{ text: string; tone: "info" | "bad" } | null>(null);

  async function act(key: string, fn: () => Promise<void>) {
    setBusy(key);
    setMessage(null);
    try {
      await fn();
    } catch (e) {
      setMessage({ text: e instanceof Error ? e.message : String(e), tone: "bad" });
    } finally {
      setBusy(null);
    }
  }

  const s = data?.summary;
  const interval = s?.trends_interval_minutes ?? null;
  const paused = !!s?.trends_paused;
  return (
    <div className="page">
      <header className="row" style={{ alignItems: "flex-end", gap: 20 }}>
        <div style={{ flex: "1 1 360px" }}>
          <div className="eyebrow">TODAY · {today()}</div>
          <h1 className="title">Today’s trends</h1>
          <p className="sub">
            United States · {paused ? "automatic X Trends pulls paused" : "X Trends pulled automatically"} ·{" "}
            {s?.pending ? "pull queued…" : s?.last_success ? `last pulled ${clock(s.last_success)}` : "not pulled yet"}
          </p>
        </div>
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            const k = keyword.trim();
            if (k.length < 2) return setMessage({ text: "Type at least 2 characters.", tone: "bad" });
            act("keyword", async () => {
              const { story_id } = await api.openKeyword(k);
              router.push(`/stories/${story_id}`);
            });
          }}
        >
          <button type="button" className="btn" disabled={busy !== null || s?.pending}
                  onClick={() => act("refresh", async () => {
                    const { queued } = await api.refresh();
                    setMessage({ text: queued ? "Trends pull queued. The collector picks it up within a few seconds." : "A pull is already queued.", tone: "info" });
                    reload();
                  })}>
            {s?.pending ? "Pull queued" : "Refresh now"}
          </button>
          <label htmlFor="kw" className="sr-only">Open a story by keyword</label>
          <input id="kw" className="input" style={{ width: 260 }} maxLength={80} placeholder="Type a keyword to open a story"
                 value={keyword} onChange={(e) => setKeyword(e.target.value)} />
          <button type="submit" className="btn btn-primary" disabled={busy !== null}>Open story</button>
        </form>
      </header>

      <div className="row" role="group" aria-label="How often to pull X Trends">
        <span className="hint">Pull Trends every</span>
        {TRENDS_INTERVALS.map(({ minutes, text }) => {
          const on = !paused && interval === minutes;
          return (
            <button key={minutes} type="button" className={`chip-btn ${on ? "on" : ""}`} aria-pressed={on}
                    disabled={!s || busy !== null}
                    onClick={() => act(`interval-${minutes}`, async () => {
                      await api.setTrendsInterval(minutes);
                      setMessage({ text: `Trends will be pulled every ${text}, starting within a few seconds.`, tone: "info" });
                      reload();
                    })}>
              {text}
            </button>
          );
        })}
        <button type="button" className={`chip-btn ${paused ? "on" : ""}`} aria-pressed={paused}
                disabled={!s || busy !== null}
                onClick={() => act("pause", async () => {
                  await api.setTrendsPaused(!paused);
                  setMessage({ text: paused
                    ? "Automatic Trends pulls resumed."
                    : "Automatic Trends pulls paused: no X API calls for Trends until you pick an interval or click Paused again. Refresh now still pulls once.",
                    tone: "info" });
                  reload();
                })}>
          Paused
        </button>
        <span className="hint">
          {!s ? "" : paused
            ? "No automatic pulls, $0/day for Trends"
            : interval === null
            ? "Using the .env default (30 min unless set)"
            : `≈ $${((24 * 60) / interval * TRENDS_PULL_USD).toFixed(2)}/day for Trends; post reads are extra`}
        </span>
      </div>

      {error && <div className="banner" role="alert">{error}</div>}
      {message && <div className={`banner ${message.tone === "info" ? "info" : ""}`} role="status">{message.text}</div>}

      <section aria-label="Today at a glance" className="stats">
        <Stat label="Spiking topics" value={s?.spikes} note={s ? `${s.spikes_open} not handled yet` : ""} />
        <Stat label="Waiting for your picks" value={s?.awaiting_selection}
              note={s?.oldest_waiting_since ? `Oldest has waited ${waited(s.oldest_waiting_since)}` : "Nothing waiting"} />
        <Stat label="In progress" value={s?.in_progress}
              note={s?.failed ? `${s.failed} failed, needs you` : "No failures"} bad={!!s?.failed} />
        <Stat label="Published today" value={s?.published_today} note={s ? `X API spend in 24 h: $${Number(s.spend_24h).toFixed(2)} of $${s.daily_budget_usd} · ${s.post_reads_24h} post reads` : ""} />
      </section>

      <section className="section">
        <div className="row" style={{ gap: 12 }}>
          <span className="pill">Spiking · to do</span>
          <span className="hint">Sorted by signal strength · shown only after rising in 2+ snapshots in a row</span>
        </div>
        {!data ? (
          <div className="card empty">Loading…</div>
        ) : data.trends.length === 0 ? (
          <div className="card empty">
            No spiking topics right now.<br />Trends are checked automatically; you can also open a story by keyword above.
          </div>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th scope="col" style={{ width: "24%" }}>Topic</th>
                  <th scope="col" style={{ width: "20%" }}>Signals</th>
                  <th scope="col" style={{ width: "13%" }}>Posts</th>
                  <th scope="col" style={{ width: "10%" }}>Rank</th>
                  <th scope="col" style={{ width: "13%" }}>Recent</th>
                  <th scope="col" style={{ width: "20%", textAlign: "right" }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {data.trends.map((t) => (
                  <TrendRow key={t.id} trend={t} busy={busy}
                            onOpen={() => act(`open-${t.id}`, async () => {
                              const { story_id } = await api.openTrend(t.id);
                              router.push(`/stories/${story_id}`);
                            })}
                            onIgnore={(reason) => act(`ignore-${t.id}`, async () => {
                              await api.ignoreTrend(t.id, reason);
                              await reload();
                            })} />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="section">
        <div className="row" style={{ gap: 12 }}>
          <span className="pill pill-outline">Handled today · {data?.decided.length ?? 0}</span>
          <span className="hint">Every decision is logged and later used to train automatic picking</span>
        </div>
        {data && data.decided.length > 0 && (
          <div className="tiles">
            {data.decided.map((d) => <DecidedTile key={`${d.kind}-${d.id}`} d={d} />)}
          </div>
        )}
      </section>
    </div>
  );
}

function Stat({ label, value, note, bad }: { label: string; value: number | undefined; note: string; bad?: boolean }) {
  return (
    <div className="card stat">
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value ?? "–"}</div>
      <div className={`stat-note ${bad ? "bad" : ""}`}>{note}</div>
    </div>
  );
}

function TrendRow({ trend: t, busy, onOpen, onIgnore }: {
  trend: Trend; busy: string | null; onOpen: () => void; onIgnore: (reason: string) => void;
}) {
  const [ignoring, setIgnoring] = useState(false);
  const last = t.history[t.history.length - 1];
  const first = t.history[0];
  const sig = t.signals;
  return (
    <tr>
      <th scope="row">
        <div className="big">{t.trend_name}</div>
        <div className="small" style={{ marginTop: 3 }}>
          {first ? `First seen ${clock(first.at)} · ${ago(first.at)}` : `Spiked ${ago(t.triggered_at)}`}
        </div>
      </th>
      <td>
        <div className="row" style={{ gap: 6 }}>
          {sig.new_entry && <span className="chip chip-dark">New entry</span>}
          {sig.rising_streak ? <span className="chip">Rising {sig.rising_streak}×</span> : null}
        </div>
      </td>
      <td>
        <div className="big">{last?.tweet_count != null ? compact(last.tweet_count) : "—"}</div>
        {sig.growth_ratio ? <div className="up">↑ {sig.growth_ratio.toFixed(1)}×</div> : <div className="small">Count not given</div>}
      </td>
      <td>
        <div className="big">{last ? `#${last.rank}` : "—"}</div>
        {sig.rank_jump ? <div className="small">↑ {sig.rank_jump} places</div> : null}
      </td>
      <td><Sparkline points={t.history} /></td>
      <td style={{ textAlign: "right" }}>
        {ignoring ? (
          <div className="reasons" style={{ justifyContent: "flex-end" }}>
            <span className="small">Why ignore?</span>
            {IGNORE_REASONS.map((r) => (
              <button key={r} type="button" className="chip-btn" disabled={busy !== null} onClick={() => onIgnore(r)}>{label(r)}</button>
            ))}
            <button type="button" className="btn-text" onClick={() => setIgnoring(false)}>Cancel</button>
          </div>
        ) : (
          <div style={{ display: "inline-flex", gap: 8 }}>
            <button type="button" className="btn btn-sm" disabled={busy !== null} onClick={() => setIgnoring(true)}>Ignore</button>
            <button type="button" className="btn btn-sm btn-primary" disabled={busy !== null} onClick={onOpen}>
              {busy === `open-${t.id}` ? "Opening…" : "Open & collect"}
            </button>
          </div>
        )}
      </td>
    </tr>
  );
}

function DecidedTile({ d }: { d: Decided }) {
  const body = (
    <>
      <div className="row" style={{ justifyContent: "space-between", gap: 8 }}>
        <span style={{ fontSize: 15, fontWeight: 700 }}>{d.trend_name}</span>
        {d.kind === "ignore_trend" ? (
          <span className="small" style={{ fontWeight: 600 }}>Ignored</span>
        ) : d.story_status ? (
          <span className={`status ${statusTone(d.story_status)}`} style={{ fontSize: 12, padding: "3px 10px" }}>{STATUS_LABELS[d.story_status]}</span>
        ) : null}
      </div>
      <div className="hint">
        {d.kind === "ignore_trend"
          ? `Reason: ${label(d.reason_tag) || "none"} · ${clock(d.decided_at)}`
          : `${d.picked ?? 0} post${d.picked === 1 ? "" : "s"} picked · opened ${clock(d.decided_at)}`}
      </div>
    </>
  );
  return d.story_id ? <Link href={`/stories/${d.story_id}`} className="card tile">{body}</Link> : <div className="card tile">{body}</div>;
}
