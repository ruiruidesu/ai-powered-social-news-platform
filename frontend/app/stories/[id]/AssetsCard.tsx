"use client";

import { useRef, useState } from "react";
import { api, type Asset, type AssetArea, type AssetKind } from "@/lib/api";

const KIND_LABELS: Record<AssetKind, string> = {
  x_video: "Post video",
  x_photo: "Post photo",
  x_gif: "Post GIF",
  x_post_card: "Post screenshot",
  page_shot: "Page screenshot",
  page_quote: "Highlighted quote",
  upload: "Uploaded",
};

const ACCEPT = "image/png,image/jpeg,image/webp,image/gif,video/mp4,video/quicktime,video/webm";
const PAGE_KINDS: AssetKind[] = ["page_shot", "page_quote"];

const GROUPS: { title: string; hint: string; has: (a: Asset) => boolean; order: AssetKind[] }[] = [
  { title: "From the posts", hint: "Media downloaded from the picked posts, and each post as X's embed shows it.",
    has: (a) => ["x_video", "x_gif", "x_photo", "x_post_card"].includes(a.kind),
    order: ["x_video", "x_gif", "x_photo", "x_post_card"] },
  { title: "Official and suggested pages", hint: "Pages the verifier listed as worth showing, and links inside the posts.",
    has: (a) => a.kind === "page_shot" && a.target_id !== null, order: ["page_shot"] },
  { title: "Pages verification cited", hint: "Each page as it is, and with the quoted line highlighted.",
    has: (a) => a.kind === "page_quote" || (a.kind === "page_shot" && a.target_id === null),
    order: ["page_quote", "page_shot"] },
  { title: "Uploaded", hint: "Your own screenshots, recordings and clips.", has: (a) => a.kind === "upload", order: ["upload"] },
];

/** The story's material for the video: what was collected, what you pick, and what needs you. */
export function AssetsCard({ storyId, area, onChanged }: { storyId: number; area: AssetArea; onChanged: () => void }) {
  const { items, targets, collecting } = area;
  const ok = items.filter((a) => a.status === "ok");
  const failed = items.filter((a) => a.status === "failed");
  const picked = ok.filter((a) => a.selected);
  const pickedSeconds = picked.reduce((n, a) => n + (a.duration_ms ?? 0) / 1000, 0);
  const needs = needGroups(failed);
  const byTarget = new Map(items.filter((a) => a.target_id !== null).map((a) => [a.target_id!, a]));
  const plan = targets.filter((t) => t.origin === "asset_plan");
  const input = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);

  async function uploadFiles(files: File[], forAsset?: number) {
    if (!files.length) return;
    setProblem(null);
    try {
      for (const [i, file] of files.entries()) {
        setUploading(`Uploading ${i + 1} of ${files.length}: ${file.name}`);
        await api.uploadAsset(storyId, file, forAsset);
      }
      onChanged();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      setUploading(null);
      if (input.current) input.current.value = "";
    }
  }

  async function collect() {
    setAsking(true);
    setProblem(null);
    try {
      await api.collectAssets(storyId);
      onChanged();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      setAsking(false);
    }
  }

  async function pick(a: Asset, selected: boolean) {
    setProblem(null);
    try {
      await api.pickAsset(storyId, a.id, selected);
      onChanged();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <div className="card" style={{ padding: 20, display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div className="stat-label">Assets for the video</div>
        <span className="row" style={{ gap: 8 }}>
          <span className="hint">
            {picked.length} picked of {ok.length}{needs.length ? ` · ${needs.length} need you` : ""}
          </span>
          <button type="button" className="btn btn-xs" disabled={collecting || asking} onClick={collect}
                  title="Look again for anything not collected yet (failed items are retried)">
            {collecting ? "Collecting…" : asking ? "Asking…" : "Collect again"}
          </button>
          <input ref={input} type="file" multiple hidden accept={ACCEPT}
                 onChange={(e) => uploadFiles(Array.from(e.target.files ?? []))} />
          <button type="button" className="btn btn-xs" disabled={uploading !== null} onClick={() => input.current?.click()}>
            {uploading ? "Uploading…" : "Upload files"}
          </button>
        </span>
      </div>
      <p className="small" style={{ margin: 0, lineHeight: 1.6 }}>
        Nothing is used until you pick it. The video runs 30 s to 1 min, so pick only what it should show: writing
        uses the picked assets only, and the AI watches each picked video to choose the seconds each shot uses.
        {picked.length > 0 && (
          <span className="hint">
            {" "}Picked: {picked.length} asset{picked.length === 1 ? "" : "s"}
            {pickedSeconds ? ` · ${Math.round(pickedSeconds)} s of video to choose from` : ""}.
          </span>
        )}
      </p>
      {collecting && (
        <span className="hint" role="status">
          Collecting now: post videos, photos and screenshots first; the pages verification finds are added when it finishes.
        </span>
      )}
      {uploading && <span className="hint" role="status">{uploading}</span>}
      {problem && <div className="banner" role="alert">{problem}</div>}
      {ok.length === 0 && !failed.length && !collecting && (
        <p className="hint" style={{ margin: 0 }}>
          Nothing yet. Collection starts as soon as you confirm the picked posts; you can upload your own any time.
        </p>
      )}

      {needs.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 10, padding: 14, borderRadius: 12,
                      border: "1px solid var(--line-2)", background: "#fffaf0" }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <b>Needs you</b>
            <span className="hint">
              The collector could not get these by itself. For a page: open it in your own Edge window (the one
              open_x_browser.bat opens), answer the site's check there if it asks, then capture. The screenshot
              and its highlighted quotes are taken from your tab and filed here.
            </span>
          </div>
          {needs.map((g) => (
            <NeedRow key={g.main.id} storyId={storyId} group={g} busy={uploading !== null}
                     onFiles={(f) => uploadFiles(f, g.main.id)} onDone={onChanged} />
          ))}
        </div>
      )}

      {plan.length > 0 && (
        <details open={plan.some((t) => !byTarget.has(t.id))}>
          <summary className="small" style={{ cursor: "pointer" }}>
            Suggested by verification: {plan.length} page{plan.length === 1 ? "" : "s"} worth showing
          </summary>
          <ol className="small" style={{ lineHeight: 1.6, margin: "8px 0 0", paddingLeft: 20 }}>
            {plan.map((t) => {
              const a = byTarget.get(t.id);
              return (
                <li key={t.id}>
                  <a href={t.url} target="_blank" rel="noopener noreferrer">{t.what}</a>
                  {t.publisher ? ` · ${t.publisher}` : ""}{t.kind !== "page" ? ` · ${t.kind}` : ""}
                  {t.why ? <span style={{ color: "var(--ink-2)" }}> — {t.why}</span> : null}
                  {" "}
                  {!a ? <span className="chip">{collecting ? "collecting" : "not collected yet"}</span>
                    : a.status === "ok" ? <a className="chip chip-dark" href={`#asset-${a.id}`}>A{a.id}</a>
                    : <span className="chip">needs you</span>}
                </li>
              );
            })}
          </ol>
        </details>
      )}

      {GROUPS.map((g) => {
        const shown = ok.filter(g.has).sort((a, b) => g.order.indexOf(a.kind) - g.order.indexOf(b.kind) || a.id - b.id);
        if (!shown.length) return null;
        return (
          <div key={g.title} style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <div className="row" style={{ gap: 8 }}><b>{g.title}</b><span className="hint">{g.hint}</span></div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))", gap: 12 }}>
              {shown.map((a) => <Tile key={a.id} a={a} onPick={(on) => pick(a, on)} />)}
            </div>
          </div>
        );
      })}
    </div>
  );
}

interface NeedGroup {
  main: Asset;          // the page screenshot when there is one, else the first failed item
  quotes: Asset[];      // the page's highlighted quotes that failed too
  page: boolean;        // a web page: can be captured in the editor's Edge
}

/** Failed assets, one row per page (its screenshot and highlighted quotes together), one per other item. */
function needGroups(failed: Asset[]): NeedGroup[] {
  const pages = new Map<string, Asset[]>();
  const out: NeedGroup[] = [];
  for (const a of failed) {
    if (PAGE_KINDS.includes(a.kind) && a.source_url) {
      pages.set(a.source_url, [...(pages.get(a.source_url) ?? []), a]);
    } else {
      out.push({ main: a, quotes: [], page: false });
    }
  }
  for (const rows of pages.values()) {
    const main = rows.find((a) => a.kind === "page_shot") ?? rows[0];
    out.push({ main, quotes: rows.filter((a) => a.kind === "page_quote"), page: true });
  }
  return out;
}

function NeedRow({ storyId, group, busy, onFiles, onDone }: {
  storyId: number; group: NeedGroup; busy: boolean; onFiles: (files: File[]) => void; onDone: () => void;
}) {
  const { main: a, quotes, page } = group;
  const input = useRef<HTMLInputElement>(null);
  const [step, setStep] = useState<"idle" | "opening" | "opened" | "capturing">("idle");
  const [note, setNote] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [over, setOver] = useState(false);
  const claims = [...a.claims, ...quotes.flatMap((q) => q.claims)]
    .filter((c, i, all) => all.findIndex((x) => x.text === c.text) === i);
  const verified = claims.filter((c) => c.verdict === "supported");
  const site = a.source_url ? hostOf(a.source_url) : null;

  async function openInEdge() {
    setStep("opening");
    setProblem(null);
    try {
      await api.openInEdge(storyId, a.id);
      setStep("opened");
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
      setStep("idle");
    }
  }

  async function capture() {
    setStep("capturing");
    setProblem(null);
    try {
      const r = await api.capturePage(storyId, a.id);
      setNote(r.not_found.length
        ? `Captured ${r.filled.length}. ${r.not_found.length} quoted line${r.not_found.length === 1 ? " was" : "s were"} not found on the page as your tab shows it; upload those or leave them.`
        : `Captured ${r.filled.length}.`);
      setStep("idle");
      onDone();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
      setStep("opened");
    }
  }

  /** The file dialog opens in Pictures (Windows saves screenshots in Pictures\Screenshots) and remembers the folder. */
  async function chooseFile() {
    const picker = (window as unknown as { showOpenFilePicker?: (o: object) => Promise<{ getFile(): Promise<File> }[]> })
      .showOpenFilePicker;
    if (!picker) return input.current?.click();
    try {
      const [handle] = await picker({
        id: "newsdesk-screenshots", startIn: "pictures", multiple: false,
        types: [{ description: "Screenshots and recordings",
                  accept: { "image/*": [".png", ".jpg", ".jpeg", ".webp", ".gif"], "video/*": [".mp4", ".mov", ".webm"] } }],
      });
      onFiles([await handle.getFile()]);
    } catch (e) {
      if (!(e instanceof DOMException && e.name === "AbortError")) input.current?.click();
    }
  }

  return (
    <div tabIndex={0} aria-label={`Needs you: ${a.description}`}
         onPaste={(e) => {
           const files = Array.from(e.clipboardData.files);
           if (files.length) { e.preventDefault(); onFiles(files.slice(0, 1)); }
         }}
         onDragOver={(e) => { e.preventDefault(); setOver(true); }}
         onDragLeave={() => setOver(false)}
         onDrop={(e) => { e.preventDefault(); setOver(false); onFiles(Array.from(e.dataTransfer.files).slice(0, 1)); }}
         style={{ display: "flex", flexDirection: "column", gap: 6, padding: 10, borderRadius: 10, outlineOffset: 2,
                  border: over ? "2px dashed var(--ink)" : "1px solid var(--line-2)", background: "#fff" }}>
      <div className="row" style={{ justifyContent: "space-between", gap: 12, alignItems: "flex-start" }}>
        <div className="small" style={{ lineHeight: 1.6, flex: 1 }}>
          <span className="chip" style={verified.length ? { background: "var(--ink)", color: "#fff" } : undefined}>
            {verified.length ? "Key source" : page ? "Useful" : "Optional"}
          </span>{" "}
          <b>{page ? `${a.attribution}${site && a.attribution !== site ? ` (${site})` : ""}` : KIND_LABELS[a.kind]}</b>
          {page && quotes.length > 0 && <span className="hint"> · page screenshot and {quotes.length} highlighted quote{quotes.length === 1 ? "" : "s"}</span>}
          {!page && <> · {a.description}</>}
          {a.source_url && (
            <div style={{ wordBreak: "break-all" }}>
              <a href={a.source_url} target="_blank" rel="noopener noreferrer">{a.source_url}</a>
            </div>
          )}
          {verified.length > 0 && (
            <div>
              Why it matters: the source for {verified.length} verified claim{verified.length === 1 ? "" : "s"} the
              voiceover can state as fact; the official page on screen shows the viewer where it comes from.
              <ul style={{ margin: "2px 0 0", paddingLeft: 18 }}>
                {verified.map((c) => <li key={c.text}>{c.text}</li>)}
              </ul>
            </div>
          )}
          {!verified.length && a.target_why && <div>Why it matters: {a.target_why}</div>}
          {quotes.length > 0 && (
            <details>
              <summary style={{ cursor: "pointer" }}>Lines to highlight</summary>
              <ul style={{ margin: 0, paddingLeft: 18 }}>{quotes.map((q) => <li key={q.id}>“{q.quote}”</li>)}</ul>
            </details>
          )}
          <div className="hint">{reason(a.error)}</div>
        </div>
        <span className="row" style={{ gap: 6, flexShrink: 0, flexWrap: "wrap", justifyContent: "flex-end" }}>
          {page ? (
            <>
              <button type="button" className={`btn btn-xs${step === "idle" ? " btn-primary" : ""}`}
                      disabled={step === "opening" || step === "capturing"} onClick={openInEdge}>
                {step === "opening" ? "Opening…" : "1. Open in my Edge"}
              </button>
              <button type="button" className={`btn btn-xs${step === "opened" ? " btn-primary" : ""}`}
                      disabled={step === "opening" || step === "capturing"} onClick={capture}>
                {step === "capturing" ? "Capturing…" : "2. Capture"}
              </button>
            </>
          ) : a.source_url ? (
            <a className="btn btn-xs" href={a.source_url} target="_blank" rel="noopener noreferrer">Open ↗</a>
          ) : null}
          <input ref={input} type="file" hidden accept={ACCEPT} onChange={(e) => onFiles(Array.from(e.target.files ?? []))} />
          <button type="button" className="btn btn-xs" disabled={busy} onClick={chooseFile}>Upload yours</button>
        </span>
      </div>
      {step === "opened" && (
        <span className="hint" role="status">
          Opened in your Edge window. If the site asks whether you are human, answer it there. When the page shows, click Capture.
        </span>
      )}
      {note && <span className="hint" role="status">{note}</span>}
      {problem && <span className="small" role="alert" style={{ color: "var(--bad)" }}>{problem}</span>}
      <span className="hint">Or take a screenshot (Win+Shift+S), click this box and press Ctrl+V, or drop a file on it.</span>
    </div>
  );
}

/** The collector's error, said for the person. */
function reason(error: string | null): string {
  if (!error) return "Could not be collected.";
  if (error.includes("bot check")) return "The site shows automated browsers a human check; the collector does not get around it.";
  if (/HTTP 40[13]/.test(error)) return "The site refused the download (it may need a login).";
  if (error.includes("HTTP 404")) return "The page was not found at this address.";
  if (error.includes("too long")) return "It took too long; Collect again may get it.";
  return error;
}

function Tile({ a, onPick }: { a: Asset; onPick: (selected: boolean) => void }) {
  const [busy, setBusy] = useState(false);
  const video = a.mime?.startsWith("video/");
  const facts = [
    a.duration_ms ? `${Math.round(a.duration_ms / 1000)} s` : null,
    a.width && a.height ? `${a.width}×${a.height}` : null,
  ].filter(Boolean).join(" · ");
  const review = a.review && a.review.sha256 === a.sha256 ? a.review : null;
  return (
    <figure id={`asset-${a.id}`} style={{ margin: 0, borderRadius: 12, overflow: "hidden", display: "flex", flexDirection: "column",
                                          scrollMarginTop: 80, border: a.selected ? "2px solid var(--ink)" : "1px solid var(--line-2)" }}>
      <div style={{ background: "#f4f4f4", height: 180, display: "flex", alignItems: "center", justifyContent: "center" }}>
        {video ? (
          <video src={a.file_url!} controls preload="metadata" style={{ maxWidth: "100%", maxHeight: 180 }} />
        ) : (
          <a href={a.file_url!} target="_blank" rel="noopener noreferrer" style={{ display: "contents" }}>
            <img src={a.file_url!} alt={a.description} loading="lazy" style={{ maxWidth: "100%", maxHeight: 180, objectFit: "contain" }} />
          </a>
        )}
      </div>
      <figcaption style={{ padding: 10, display: "flex", flexDirection: "column", gap: 6 }}>
        <div className="row" style={{ gap: 6 }}>
          <span className="chip chip-dark">A{a.id}</span>
          <span className="chip">{KIND_LABELS[a.kind]}</span>
        </div>
        <span className="small" style={{ color: "var(--ink-2)", lineHeight: 1.5, display: "-webkit-box", WebkitLineClamp: 3,
                                         WebkitBoxOrient: "vertical", overflow: "hidden" }} title={a.description}>
          {a.description}
        </span>
        <span className="small">
          {a.source_url ? <a href={a.source_url} target="_blank" rel="noopener noreferrer">{a.attribution}</a> : a.attribution}
          {facts ? ` · ${facts}` : ""}
        </span>
        <button type="button" aria-pressed={a.selected} disabled={busy}
                className={`btn btn-xs${a.selected ? " btn-primary" : ""}`} style={{ alignSelf: "flex-start" }}
                onClick={async () => { setBusy(true); await onPick(!a.selected); setBusy(false); }}>
          {a.selected ? "✓ In the video" : "Use in the video"}
        </button>
        {review && (
          <details className="small">
            <summary style={{ cursor: "pointer" }}>What the AI saw</summary>
            <p style={{ margin: "4px 0" }}>{review.summary}</p>
            <ul style={{ margin: 0, paddingLeft: 18, lineHeight: 1.5 }}>
              {review.segments.map((s) => (
                <li key={s.start_s}>
                  <a href={`${a.file_url}#t=${s.start_s},${s.end_s}`} target="_blank" rel="noopener noreferrer">
                    {mmss(s.start_s)}–{mmss(s.end_s)}
                  </a>{" "}{s.shows}{s.speech ? <span className="hint"> · “{s.speech}”</span> : null}
                </li>
              ))}
            </ul>
          </details>
        )}
      </figcaption>
    </figure>
  );
}

export function mmss(seconds: number): string {
  const s = Math.max(0, seconds);
  return `${Math.floor(s / 60)}:${(s % 60).toFixed(1).padStart(4, "0")}`;
}

function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}
