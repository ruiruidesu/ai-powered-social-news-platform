"""Fill Dreamina's AI Video form in the user's own Edge window from a story's edit script.

The browser is the one `open_x_browser.bat` opens (CDP on port 9333), signed in to Dreamina by the person.
Nothing here signs in, buys credits or gets past a check. Filling the form costs nothing; only the
Generate button spends credits, and `DreaminaForm.generate` is called only after the person typed yes.

Dreamina opens its file picker with `window.showOpenFilePicker`, so references are handed to the page
by answering that call with our own files (no OS dialog). Each file is named after its asset (A26.png),
which is the name the @ menu shows, so the prompt can mention it as a reference chip.

Dreamina refuses images more extreme than 1:2.5 and more than 30 s of video in all. `prepare_files`
fits the files with ffmpeg without changing what they show: a too-tall or too-wide image gets black
bars, and a video is cut to the seconds the edit script uses (the clip the AI chose after watching it).
"""

from __future__ import annotations

import base64
import math
import mimetypes
import logging
import re
import sys
import shutil
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

log = logging.getLogger("newsdesk.dreamina")
CDP_URL = "http://127.0.0.1:9333"
HOME_URL = "https://dreamina.capcut.com/ai-tool/home"
MAX_REFERENCES = 50
MAX_VIDEO_S = 30.0
MAX_IMAGE_RATIO = 2.5          # Dreamina: "Image should be between 1:2.5 and 2.5:1"
PAD_TO_RATIO = 2.4             # a little inside the limit

# Every Dreamina DOM selector lives here (their class names carry build hashes; we match the stable prefix).
SELECTORS = {
    "form": "div[class*=dimension-layout-]:visible",
    "tab": "button",                                         # by exact name: AI Video
    "model_trigger": "button[class*=trigger-], [role=combobox]:has([class*=model-label-])",   # older / newer page
    "model_label": "[class*=model-label-]",
    "popup": ".lv-trigger",
    "mode_trigger": "div[class*=feature-select]",
    "mode_option": ".lv-select-option",
    "ratio_trigger": "button[class*=button-]",               # the one whose text has P (480P, 720P)
    "duration_slider": "[role=slider][aria-label=Duration]",
    "upload": "[class*=reference-upload]",
    "remove_reference": "button[data-native-reference-action=remove]",
    "reference": "[class*=reference-item] img",
    "prompt": ".tiptap.ProseMirror[role=textbox]",
    "mention_option": ".lv-select-option:visible",   # closed menus stay in the DOM, hidden
    "generate": "button[data-testid=\"dreamina.generator.submit\"]:visible",   # a collapsed copy is hidden
}


class DreaminaError(RuntimeError):
    pass


class EdgeNotOpen(DreaminaError):
    pass


class Cancelled(DreaminaError):
    """The story left the video step while we waited."""


@dataclass(frozen=True)
class Generated:
    path: Path
    sha256: str
    duration_s: float | None
    source_url: str
    workspace: str | None
    record: str | None = None        # Dreamina's id for this one generation in the session
    seen: tuple[str, ...] = ()       # every generation the session showed then (none of them is new later)


# One generation in a Dreamina session ("record"), read from the page's own attributes, never its
# text: Edge may translate the page. The newest is last. A pending card holds a decorative video too.
RECORDS_JS = """() => [...document.querySelectorAll('[data-generated-record-key]')].map(r => {
  const st = r.querySelector('[data-ccfmp-feed-data-status]');
  const status = st ? st.getAttribute('data-ccfmp-feed-data-status') : null;
  const v = [...r.querySelectorAll('video')].find(v => /^https?:/.test(v.currentSrc || v.src || '')
                                                   && !/\\/static\\//.test(v.currentSrc || v.src));
  const badge = r.querySelector('[class*=progress-badge]');
  const pct = badge ? (badge.textContent.match(/(\\d{1,3})\\s*%/) || [])[1] : null;
  const state = status === 'pending' ? 'generating' : status === 'error' ? 'failed' : v ? 'done' : 'loading';
  return {key: r.getAttribute('data-generated-record-key'), state, percent: pct ? +pct : null,
          src: state === 'done' ? (v.currentSrc || v.src) : null,
          duration: state === 'done' && isFinite(v.duration) ? v.duration : null};
})"""


def records(page) -> list[dict]:
    """The generations a Dreamina session page shows, oldest first: key, state, percent, src, duration."""
    try:
        return page.evaluate(RECORDS_JS)
    except Exception:   # a tab closing or navigating
        return []


def workspace_of(url: str) -> str | None:
    m = re.search(r"workspace=(\w+)", url)
    return m.group(1) if m else None


@dataclass(frozen=True)
class Settings:
    model: str = "Dreamina Seedance 2.5 Draft"
    mode: str = "Omni reference"
    ratio: str = "9:16"
    resolution: str = "480P"
    duration_s: int = 30


@dataclass(frozen=True)
class Reference:
    name: str          # A26: the asset id the edit script uses, and the name Dreamina's @ menu shows
    path: Path
    mime: str
    width: int | None = None
    height: int | None = None
    clip: tuple[float, float] | None = None   # for a video: the seconds the edit script uses
    note: str = ""                             # what prepare_files did to the file

    @property
    def is_video(self) -> bool:
        return self.mime.startswith("video/")


@dataclass(frozen=True)
class Mention:
    name: str


@dataclass(frozen=True)
class Plan:
    settings: Settings
    references: list[Reference]
    prompt: list[str | Mention]   # text pieces and @ mentions, in order
    part: int = 1                 # which of the script's Dreamina videos this is (longer scripts take several)
    parts: int = 1

    def prompt_text(self) -> str:
        return "".join(p if isinstance(p, str) else f"@{p.name}" for p in self.prompt)


def narration_markers(plan: Plan) -> tuple[str, ...]:
    """The part's narration lines: they identify its Dreamina session, whatever else is on the page."""
    return tuple(re.findall(r'Narration: "([^"]+)"', plan.prompt_text()))


def mmss(s: float) -> str:
    s = round(s)
    return f"{s // 60}:{s % 60:02d}"


def split_shots(shots: list[dict], max_s: float = MAX_VIDEO_S) -> list[list[dict]]:
    """Cut a script into parts Dreamina can make (at most `max_s` each), only between shots.

    Nothing is shortened: a longer script becomes more parts, each cut at the shot boundary nearest
    an even split. A single shot longer than `max_s` can't be made and is refused.
    """
    for i, shot in enumerate(shots, 1):
        if float(shot["end_s"]) - float(shot["start_s"]) > max_s:
            raise DreaminaError(f"shot {i} alone runs {float(shot['end_s']) - float(shot['start_s']):.1f}s; "
                                f"one Dreamina video is at most {max_s:.0f}s, and a shot is never cut")
    parts, i, begin = [], 0, float(shots[0]["start_s"])
    end = float(shots[-1]["end_s"])
    while True:
        remaining = end - begin
        if remaining <= max_s:
            parts.append(shots[i:])
            return parts
        target = begin + remaining / math.ceil(remaining / max_s)
        cuts = [j for j in range(i, len(shots) - 1) if float(shots[j]["end_s"]) - begin <= max_s]
        j = min(cuts, key=lambda j: abs(float(shots[j]["end_s"]) - target))
        parts.append(shots[i:j + 1])
        i, begin = j + 1, float(shots[j]["end_s"])


def build_plans(edit_script: dict, assets: list[dict], asset_root: Path, settings: Settings | None = None) -> list[Plan]:
    """The Dreamina forms for one edit script: one per part of at most 30 s (see split_shots)."""
    parts = split_shots(edit_script["shots"])
    return [_plan(part, assets, asset_root, settings, n, len(parts)) for n, part in enumerate(parts, 1)]


def build_plan(edit_script: dict, assets: list[dict], asset_root: Path, settings: Settings | None = None) -> Plan:
    """The single Dreamina form for a script of at most 30 s (longer ones need build_plans)."""
    plans = build_plans(edit_script, assets, asset_root, settings)
    if len(plans) > 1:
        raise DreaminaError(f"the edit script runs {float(edit_script['shots'][-1]['end_s']):.0f}s; "
                            f"it is made as {len(plans)} Dreamina videos (build_plans)")
    return plans[0]


def _plan(shots: list[dict], assets: list[dict], asset_root: Path, settings: Settings | None,
          part: int, parts: int) -> Plan:
    """One Dreamina form: the picked assets these shots show, and a shot-by-shot prompt.

    Only assets that are picked, collected and on disk are sent; a shot naming anything else is refused,
    so the video can't quietly lose a shot the person approved. Times start at 0 in each part.
    """
    by_ref = {f"A{a['id']}": a for a in assets}
    refs: dict[tuple[str, tuple | None], Reference] = {}   # one reference per asset and clip
    shot_keys: list[list[tuple]] = []
    for shot in shots:
        used = []
        clip = shot.get("clip")
        for asset_name in shot["source_refs"]:
            if not asset_name.startswith("A"):
                continue          # F/P refs are claims and posts, not pictures
            a = by_ref.get(asset_name)
            if a is None or not a.get("selected") or a.get("status") != "ok" or not a.get("path"):
                raise DreaminaError(f"shot shows {asset_name}, which is not a picked, collected asset")
            path = asset_root / a["path"]
            if not path.is_file():
                raise DreaminaError(f"{asset_name}: file missing at {path}")
            mime = a.get("mime") or mimetypes.guess_type(path)[0] or ""
            span = None
            if mime.startswith("video/"):
                if not clip or clip.get("asset") != asset_name:
                    raise DreaminaError(f"shot uses the video {asset_name} without saying which seconds")
                span = (float(clip["start_s"]), float(clip["end_s"]))
            key = (asset_name, span)
            if key not in refs:
                refs[key] = Reference(asset_name, path, mime, a.get("width"), a.get("height"), span)
            used.append(key)
        shot_keys.append(used)
    # the same video cut two ways becomes two references: A12a, A12b
    for asset_name in {k[0] for k in refs}:
        keys = [k for k in refs if k[0] == asset_name]
        if len(keys) > 1:
            for i, k in enumerate(keys):
                refs[k] = replace(refs[k], name=f"{asset_name}{chr(ord('a') + i)}")
    shot_refs = [[refs[k] for k in used] for used in shot_keys]
    where = f" in part {part}" if parts > 1 else ""
    video_s = sum(r.clip[1] - r.clip[0] for r in refs.values() if r.clip)
    if video_s > MAX_VIDEO_S:
        raise DreaminaError(f"the clips{where} add up to {video_s:.1f}s of video; "
                            f"Dreamina takes at most {MAX_VIDEO_S:.0f}s")
    if not refs:
        raise DreaminaError(f"the edit script{where} shows no picked asset")
    if len(refs) > MAX_REFERENCES:
        raise DreaminaError(f"{len(refs)} references{where}; Dreamina takes at most {MAX_REFERENCES}")

    t0 = float(shots[0]["start_s"])
    length = float(shots[-1]["end_s"]) - t0
    base = settings or Settings()
    settings = Settings(base.model, base.mode, base.ratio, base.resolution,
                        min(30, max(4, math.ceil(length))) if settings is None or parts > 1 else base.duration_s)
    orientation = "vertical" if settings.ratio in ("9:16", "3:4") else "horizontal"
    joined = (f"This is part {part} of {parts} of one news video; the parts are joined end to end, so start "
              "and end on a clean cut. ") if parts > 1 else ""
    prompt: list[str | Mention] = [
        f"A {settings.duration_s}-second {orientation} ({settings.ratio}) news video edited from the reference "
        f"screenshots and footage only. {joined}Show each reference as it is: do not redraw, restyle or "
        "animate its content, and do not invent text, logos, people or numbers. Keep the text in screenshots "
        "sharp and readable; slow pans and zooms over a screenshot are fine. Cut at the times given.\n"
    ]
    for i, shot in enumerate(shots, 1):
        prompt.append(f"Shot {i} ({float(shot['start_s']) - t0:.1f}-{float(shot['end_s']) - t0:.1f}s): ")
        for j, ref in enumerate(shot_refs[i - 1]):
            if j:
                prompt.append(" and ")
            if ref.clip:
                prompt += ["play ", Mention(ref.name), f" ({ref.clip[1] - ref.clip[0]:.0f}s clip)"]
            else:
                prompt += ["show ", Mention(ref.name)]
        prompt.append(f". {shot['visual'].strip()}")
        if shot.get("on_screen_text"):
            prompt.append(f' Caption: "{shot["on_screen_text"].strip()}".')
        if shot.get("voiceover"):
            prompt.append(f' Narration: "{shot["voiceover"].strip()}"')
        prompt.append("\n")
    return Plan(settings, list(refs.values()), prompt, part, parts)


def find_ffmpeg(given: str | None = None) -> str:
    for candidate in (given, shutil.which("ffmpeg")):
        if candidate and Path(candidate).is_file():
            return candidate
    raise DreaminaError("ffmpeg not found: install it, or pass --ffmpeg C:\\path\\to\\ffmpeg.exe")


def prepare_files(plan: Plan, ffmpeg: str, workdir: Path) -> Plan:
    """Fit each reference to Dreamina's upload rules, writing copies to `workdir` (originals untouched)."""
    workdir.mkdir(parents=True, exist_ok=True)
    out = []
    for ref in plan.references:
        if ref.is_video:
            start, end = ref.clip
            dst = workdir / f"{ref.name}.mp4"
            _run(ffmpeg, ["-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(ref.path),
                          "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                          "-c:a", "aac", "-movflags", "+faststart", str(dst)])
            out.append(replace(ref, path=dst, mime="video/mp4", note=f"cut to {mmss(start)}-{mmss(end)}"))
            continue
        w, h = ref.width, ref.height
        if w and h and max(w / h, h / w) > MAX_IMAGE_RATIO:
            if h > w:
                pad = f"pad=ceil(ih/{PAD_TO_RATIO}/2)*2:ih:(ow-iw)/2:0:black"
            else:
                pad = f"pad=iw:ceil(iw/{PAD_TO_RATIO}/2)*2:0:(oh-ih)/2:black"
            dst = workdir / f"{ref.name}.png"
            _run(ffmpeg, ["-i", str(ref.path), "-vf", pad, "-frames:v", "1", str(dst)])
            out.append(replace(ref, path=dst, mime="image/png", note="black bars added (too tall/wide for Dreamina)"))
            continue
        out.append(ref)
    return replace(plan, references=out)


def _run(ffmpeg: str, args: list[str]) -> None:
    r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise DreaminaError(f"ffmpeg failed: {r.stderr.strip()[-300:]}")


def _streams(ffmpeg: str, path: Path) -> tuple[tuple[int, int], bool]:
    """(width, height) of the video and whether it has sound, read from ffmpeg's own report."""
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    size = re.search(r"Video: .*?, (\d{2,5})x(\d{2,5})", r.stderr)
    if not size:
        raise DreaminaError(f"{path.name} has no video stream")
    return (int(size.group(1)), int(size.group(2))), "Audio:" in r.stderr


def join_videos(ffmpeg: str, paths: list[Path], dest: Path) -> None:
    """Join the parts end to end into one file (re-encoded, so parts that differ slightly still fit)."""
    info = [_streams(ffmpeg, p) for p in paths]
    (w, h), sound = info[0][0], all(a for _, a in info)
    chains, inputs = [], []
    for i, p in enumerate(paths):
        inputs += ["-i", str(p)]
        chains.append(f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
                      f"setsar=1,fps=30[v{i}]")
        if sound:
            chains.append(f"[{i}:a]aresample=44100,aformat=channel_layouts=stereo[a{i}]")
    pairs = "".join(f"[v{i}]" + (f"[a{i}]" if sound else "") for i in range(len(paths)))
    chains.append(f"{pairs}concat=n={len(paths)}:v=1:a={1 if sound else 0}[v]" + ("[a]" if sound else ""))
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run(ffmpeg, [*inputs, "-filter_complex", ";".join(chains), "-map", "[v]", *(["-map", "[a]"] if sound else []),
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                  *(["-c:a", "aac"] if sound else []), "-movflags", "+faststart", str(dest)])


class DreaminaForm:
    """The AI Video form on the Dreamina tab in the user's Edge. Call `close()` when done (Edge stays open)."""

    def __init__(self, cdp_url: str = CDP_URL) -> None:
        from playwright.sync_api import Error, sync_playwright

        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.connect_over_cdp(cdp_url)
        except Error as e:
            self._pw.stop()
            raise EdgeNotOpen("Edge isn't open for automation: double-click open_x_browser.bat first") from e
        pages = [p for c in self._browser.contexts for p in c.pages if "dreamina.capcut.com" in p.url]
        # The form's tab: one on the home page. A tab showing a session is never taken over: it may be
        # a generation the person started from an earlier form, still running.
        pages = [p for p in pages if "/ai-tool/home" in p.url]
        if pages:
            self.page = pages[-1]
        else:
            self.page = self._browser.contexts[0].new_page()
            self.page.goto(HOME_URL, wait_until="domcontentloaded")
        self.page.bring_to_front()
        self.page.locator(SELECTORS["form"]).first.wait_for(timeout=30000)
        self.form = self.page.locator(SELECTORS["form"]).first

    def go_home(self) -> None:
        """Start from the home page: Generate there opens a new session holding only this video.
        The form is found by its English labels, so a tab Edge translates (it keeps translating a
        tab once asked) is left as it is and the form is filled in a fresh tab instead."""
        self.page.goto(HOME_URL, wait_until="domcontentloaded")
        self.page.locator(SELECTORS["form"]).first.wait_for(timeout=30000)
        self.page.wait_for_timeout(2000)   # Edge translates a moment after the page loads
        if not (self.page.evaluate("document.documentElement.lang") or "en").lower().startswith("en"):
            self.page = self.page.context.new_page()
            self.page.goto(HOME_URL, wait_until="domcontentloaded")
            self.page.bring_to_front()
            self.page.locator(SELECTORS["form"]).first.wait_for(timeout=30000)
        self.form = self.page.locator(SELECTORS["form"]).first
        # an earlier attempt's form still filled in another tab would invite a second Generate: clear it
        for other in self.page.context.pages:
            if other is not self.page and "dreamina.capcut.com/ai-tool/home" in other.url:
                try:
                    if 'Narration: "' in other.locator("body").inner_text(timeout=3000):
                        other.goto(HOME_URL, wait_until="domcontentloaded")
                except Exception:
                    pass

    def _holds(self, page, markers: tuple[str, ...]) -> bool:
        """The session shown in `page` was made from this script: every narration line is on it."""
        if not markers:
            return True
        try:
            text = re.sub(r"\s+", " ", page.locator("body").inner_text())
        except Exception:   # a tab closing or navigating
            return False
        return all(re.sub(r"\s+", " ", m) in text for m in markers)

    def wait_for_video(self, report, keep_going, *, markers: tuple[str, ...] = (), exclude: set[str] = frozenset(),
                       click_timeout_s: float = 3 * 3600, generate_timeout_s: float = 3600,
                       poll_s: float = 5) -> dict:
        """Wait for the person to click Generate, follow the progress, return the finished generation.

        Counts a generation we saw start in the form's tab, or a finished session open in any tab whose
        page holds every one of `markers` (this script's narration lines): a video made earlier from the
        same script. Generations in `exclude` (used before) never count. Any other video is not ours.
        `report(phase, **details)` is called on every change; `keep_going()` False cancels.
        Returns {src, duration, workspace, record, seen}.
        """
        import time
        started, generating_since = time.monotonic(), None
        watched: str | None = None
        ours: set[str] = set()   # sessions seen to hold this script (a False is checked again: pages load late)
        last: tuple | None = None
        beat = time.monotonic()
        while True:
            if not keep_going():
                raise Cancelled("the story left the video step")
            if last is not None and time.monotonic() - beat > 60:   # keeps the job's lease while it waits
                report(last[0], **({"percent": int(last[1])} if last[0] == "generating" and last[1] else {}))
                beat = time.monotonic()
            workspace = workspace_of(self.page.url)
            recs = records(self.page) if "/ai-tool/generate" in self.page.url else []
            new = [r for r in recs if r["key"] not in exclude]
            newest = new[-1] if new else None
            if newest and workspace not in ours and self._holds(self.page, markers):
                ours.add(workspace)
            if newest and workspace not in ours:
                newest = None   # the person is looking at another session in this tab: not this video
            if newest and newest["state"] == "generating":
                watched = watched or workspace
                generating_since = generating_since or time.monotonic()
                state = ("generating", newest["percent"])
                if state != last:
                    report("generating", percent=newest["percent"], workspace=workspace)
                    last = state
            elif newest and watched == workspace and newest["state"] == "failed":
                raise DreaminaError("Dreamina says the generation failed")
            elif newest and newest["state"] == "done":
                return {"src": newest["src"], "duration": newest["duration"], "workspace": workspace,
                        "record": newest["key"], "seen": [r["key"] for r in recs]}
            elif (earlier := self._finished_session(markers, exclude)) is not None:
                return earlier
            elif last is None or last[0] != "ready":
                report("ready")
                last = ("ready", None)
            if generating_since is None and time.monotonic() - started > click_timeout_s:
                raise DreaminaError("nobody clicked Generate in Dreamina; the form is still filled there")
            if generating_since is not None and time.monotonic() - generating_since > generate_timeout_s:
                raise DreaminaError("Dreamina has been generating for over an hour")
            self.page.wait_for_timeout(int(poll_s * 1000))

    def _finished_session(self, markers: tuple[str, ...], exclude: set[str] = frozenset(),
                          states: tuple[str, ...] = ("done",)) -> dict | None:
        """A Dreamina session, open in any tab, made from this very script (every marker on its page),
        whose newest generation not used before is in `states`."""
        if not markers:
            return None
        for page in [p for p in self.page.context.pages if "dreamina.capcut.com/ai-tool/generate" in p.url]:
            recs = records(page)
            new = [r for r in recs if r["key"] not in exclude]
            if not new or new[-1]["state"] not in states:
                continue
            if self._holds(page, markers):
                return {"src": new[-1]["src"], "duration": new[-1]["duration"], "workspace": workspace_of(page.url),
                        "record": new[-1]["key"], "seen": [r["key"] for r in recs]}
        return None

    def download(self, url: str, dest: Path) -> None:
        """Save the finished video. Its address is a signed CDN link, so a plain download works and
        doesn't depend on the tab (one made through the browser is cut off when the person clicks
        around in Dreamina meanwhile); the browser's own session is the fallback."""
        import urllib.request

        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://dreamina.capcut.com/"})
            with urllib.request.urlopen(req, timeout=300) as r:
                body = r.read()
        except OSError as exc:
            log.info("plain download failed (%s); trying through the browser", exc)
            response = self.page.context.request.get(url, timeout=300000)
            if not response.ok:
                raise DreaminaError(f"downloading the video failed: HTTP {response.status}")
            body = response.body()
        if len(body) < 1000:
            raise DreaminaError("the downloaded video is empty")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)

    def close(self) -> None:
        self._pw.stop()   # never browser.close(): that would close the person's Edge

    # -- settings ---------------------------------------------------------------------------------

    def open_video_tab(self) -> None:
        self.form.get_by_role("button", name="AI Video", exact=True).click()
        self.page.wait_for_timeout(1000)

    def set_settings(self, s: Settings) -> None:
        f, page = self.form, self.page
        model = f.locator(SELECTORS["model_trigger"]).first

        def model_name() -> str:
            label = model.locator(SELECTORS["model_label"])
            return (label.first if label.count() else model).inner_text().strip()

        if model_name() != s.model:
            model.click()
            page.locator(SELECTORS["popup"] + ":visible").get_by_text(s.model, exact=True).first.click()
            page.wait_for_timeout(1200)
            if model_name() != s.model:
                raise DreaminaError(f"could not choose the model {s.model}")
        mode = f.locator(SELECTORS["mode_trigger"]).first
        if mode.inner_text().strip() != s.mode:
            mode.click()
            page.locator(SELECTORS["mode_option"]).filter(has_text=re.compile(f"^{re.escape(s.mode)}$")).first.click()
            page.wait_for_timeout(800)
        ratio = f.locator(SELECTORS["ratio_trigger"]).filter(has_text=re.compile(r"\d+:\d+")).first
        if ratio.inner_text().split() != [s.ratio, s.resolution]:
            ratio.click()
            pop = page.locator(".lv-popover-content-inner").filter(has_text="Aspect ratio").first
            pop.get_by_text(s.ratio, exact=True).first.click()
            pop.get_by_text(s.resolution, exact=True).first.click()
            page.keyboard.press("Escape")
            page.wait_for_timeout(600)
            got = ratio.inner_text().split()
            if got != [s.ratio, s.resolution]:
                raise DreaminaError(f"ratio/resolution is {' '.join(got)}, wanted {s.ratio} {s.resolution}")
        duration = f.locator("button").filter(has_text=re.compile(r"^\s*\d+s\s*$")).first
        if duration.inner_text().strip() != f"{s.duration_s}s":
            duration.click()
            slider = page.locator(SELECTORS["duration_slider"]).first
            slider.focus()
            for _ in range(80):
                now = int(slider.get_attribute("aria-valuenow") or 0)
                if now == s.duration_s:
                    break
                page.keyboard.press("ArrowRight" if now < s.duration_s else "ArrowLeft")
            page.keyboard.press("Escape")
            page.wait_for_timeout(600)
            if duration.inner_text().strip() != f"{s.duration_s}s":
                raise DreaminaError(f"duration is {duration.inner_text().strip()}, wanted {s.duration_s}s")

    # -- references and prompt --------------------------------------------------------------------

    def clear(self) -> None:
        """Remove earlier references and prompt text, so a rerun doesn't pile up."""
        for _ in range(MAX_REFERENCES + 5):
            remove = self.form.locator(SELECTORS["remove_reference"])
            if not remove.count():
                break
            self.form.locator("[class*=reference-group-hover-trigger]").first.hover()
            remove.first.click(force=True)
            self.page.wait_for_timeout(300)
        box = self.form.locator(SELECTORS["prompt"]).first
        self._focus(box)
        self.page.keyboard.press("Control+A")
        self.page.keyboard.press("Backspace")

    def upload(self, refs: list[Reference]) -> None:
        files = [{"name": f"{r.name}{r.path.suffix}", "mime": r.mime,
                  "b64": base64.b64encode(r.path.read_bytes()).decode()} for r in refs]
        self.page.evaluate("""(files) => {
          const handles = files.map(f => {
            const bin = atob(f.b64); const u = new Uint8Array(bin.length);
            for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
            const file = new File([u], f.name, {type: f.mime, lastModified: Date.now()});
            return {kind: 'file', name: f.name, getFile: async () => file, isSameEntry: async () => false};
          });
          const original = window.showOpenFilePicker;
          window.showOpenFilePicker = async () => { window.showOpenFilePicker = original; return handles; };
        }""", files)
        self.page.evaluate("""() => { window.__dreaminaMsgs = []; if (window.__dreaminaObs) return;
          window.__dreaminaObs = new MutationObserver(ms => { for (const m of ms) for (const n of m.addedNodes) {
            const t = (n.innerText || '').trim(); if (t && t.length < 300) window.__dreaminaMsgs.push(t); } });
          window.__dreaminaObs.observe(document.body, {childList: true, subtree: true}); }""")
        self.form.locator(SELECTORS["upload"]).first.click()
        want = {f"{r.name}" for r in refs}
        seen: set[str] = set()
        for _ in range(40):           # Dreamina reviews each upload first; videos take longest
            self.page.wait_for_timeout(3000)
            seen = self.mention_names()
            if want <= seen:
                return
        said = [m for m in self.page.evaluate("() => window.__dreaminaMsgs") if "Upload references" not in m]
        raise DreaminaError(f"Dreamina has {len(want & seen)} of {len(want)} references (missing "
                            f"{', '.join(sorted(want - seen))})"
                            + (f"; it said: {' / '.join(dict.fromkeys(said))}" if said else "; check the page"))

    def mention_names(self) -> set[str]:
        """The reference names the prompt's @ menu offers right now (types @, reads, then takes it back)."""
        box = self.form.locator(SELECTORS["prompt"]).first
        self._focus(box)
        self.page.keyboard.press("Control+End")
        self.page.keyboard.type("@")
        self.page.wait_for_timeout(700)
        # a video's option reads "00:06\nA12": the name is the last line
        names = {t.strip().split("\n")[-1].strip() for t in self.page.locator(SELECTORS["mention_option"]).all_inner_texts()}
        self.page.keyboard.press("Backspace")   # deleting the @ closes the menu (Escape would mute it for later)
        return {n for n in names if n}

    def write_prompt(self, plan: Plan) -> None:
        """Put the prompt in Dreamina's editor, each @ mention as a real reference chip.

        The @ menu doesn't open once the prompt runs to several lines, so each reference is first chosen
        once from the menu in the empty editor (that's where we learn the chip's reference id), and then
        the whole prompt goes in as one document through the editor's own setContent command.
        """
        box = self.form.locator(SELECTORS["prompt"]).first
        kb = self.page.keyboard
        names = list(dict.fromkeys(p.name for p in plan.prompt if isinstance(p, Mention)))
        ids: dict[str, str] = {}
        for name in names:
            self._focus(box)
            kb.press("Control+A")
            kb.press("Backspace")
            self._mention(name)
            chips = box.evaluate("""e => (e.editor.getJSON().content || []).flatMap(p => p.content || [])
                .filter(n => n.type === 'referenceMentionTag').map(n => n.attrs)""")
            if len(chips) != 1:
                raise DreaminaError(f"choosing @{name} left {len(chips)} chips in the prompt")
            ids[name] = chips[0]
        paragraphs: list[list[dict]] = [[]]
        for piece in plan.prompt:
            if isinstance(piece, Mention):
                paragraphs[-1].append({"type": "referenceMentionTag", "attrs": ids[piece.name]})
                continue
            for k, line in enumerate(piece.split("\n")):
                if k:
                    paragraphs.append([])
                if line:
                    paragraphs[-1].append({"type": "text", "text": line})
        doc = {"type": "doc", "content": [{"type": "paragraph", **({"content": p} if p else {})}
                                          for p in paragraphs if p]}
        box.evaluate("(e, doc) => e.editor.chain().focus().setContent(doc, true).focus('end').run()", doc)
        kb.type(" ")                  # one real keystroke, so the page's own input handlers see the prompt
        chips = box.locator(".node-referenceMentionTag").count()
        want = sum(isinstance(p, Mention) for p in plan.prompt)
        if chips != want:
            raise DreaminaError(f"the prompt has {chips} reference chips, wanted {want}")

    def _focus(self, box) -> None:
        # focus, never click: an empty prompt shows a placeholder with its own @ button in the middle
        box.focus()
        self.page.keyboard.press("Control+End")

    def _mention(self, name: str) -> None:
        """Insert @name as a reference chip: type it (the menu filters), then Enter on the exact match.

        The menu can open off-screen above a long prompt, so it is driven by keyboard, not clicks.
        """
        kb = self.page.keyboard
        kb.type("@")                      # the menu opens on @, then filters as the name is typed
        self.page.wait_for_timeout(600)
        kb.type(name, delay=60)
        self.page.wait_for_timeout(800)
        misses = 0
        for _ in range(16):
            current = self.page.evaluate("""() => { const e = [...document.querySelectorAll('.lv-select-option')]
                .find(e => e.getBoundingClientRect().width && e.className.includes('hover'));
                return e ? e.innerText.trim().split('\\n').pop().trim() : null; }""")
            if current == name:
                kb.press("Enter")
                self.page.wait_for_timeout(250)
                return
            if current is None:
                misses += 1
                if misses > 4:
                    break
                self.page.wait_for_timeout(500)
                continue
            kb.press("ArrowDown")
            self.page.wait_for_timeout(100)
        shown = self.page.evaluate("""() => [...document.querySelectorAll('.lv-select-option')]
            .filter(e => e.getBoundingClientRect().width).map(e => e.innerText.trim().split('\\n').pop())""")
        tail = self.form.locator(SELECTORS["prompt"]).first.inner_text()[-40:]
        raise DreaminaError(f"the @ menu doesn't offer {name} (menu: {shown[:8]}; prompt ends {tail!r})")

    def cost(self) -> str:
        """The credit cost Dreamina shows next to Generate (as text: e.g. '390')."""
        text = self.form.inner_text()
        m = re.search(r"Effects\s+(?:Unlimited\s+)?(\d+)", text)
        return m.group(1) if m else "?"

    def screenshot(self, path: Path) -> None:
        self.form.scroll_into_view_if_needed()
        self.page.screenshot(path=str(path))

    def generate(self) -> None:
        button = self.form.locator(SELECTORS["generate"]).first
        if button.is_disabled():
            raise DreaminaError("Generate is disabled on the page")
        button.click()

    def fill(self, plan: Plan) -> None:
        self.open_video_tab()
        self.clear()
        self.set_settings(plan.settings)
        self.upload(plan.references)
        self.write_prompt(plan)


def bring_to_front(cdp_url: str = CDP_URL) -> str:
    """Show the Dreamina tab in the person's Edge (where they click Generate). Returns its URL."""
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.connect_over_cdp(cdp_url)
        except Error as e:
            raise EdgeNotOpen("Edge isn't open for automation: double-click open_x_browser.bat first") from e
        pages = [p for c in browser.contexts for p in c.pages if "dreamina.capcut.com" in p.url]
        if not pages:
            raise DreaminaError("there is no Dreamina tab in your Edge yet")
        pages[-1].bring_to_front()
        return pages[-1].url


def make_video(plan: Plan, *, ffmpeg: str, workdir: Path, out_dir: Path, report, keep_going,
               exclude: set[str] = frozenset(), cdp_url: str = CDP_URL) -> Generated:
    """The whole video step in the person's Edge: fill the form, wait for their Generate, save the video."""
    import hashlib

    plan = prepare_files(plan, ffmpeg, workdir)
    report("preparing")
    form = DreaminaForm(cdp_url)
    try:
        # this part may already be generating or made, from an earlier attempt's form: take that one,
        # never a second Generate for the same part
        started = form._finished_session(narration_markers(plan), set(exclude), states=("generating", "done"))
        if started is not None:
            form.close()
            form = None
            return follow_video(started["workspace"], set(exclude), out_dir=out_dir, report=report,
                                keep_going=keep_going, cdp_url=cdp_url)
        form.go_home()
        form.fill(plan)
        report("ready", cost=form.cost(), references=[r.name for r in plan.references],
               settings=plan.settings.__dict__, prompt=plan.prompt_text())
        markers = narration_markers(plan)
        found = form.wait_for_video(
            lambda phase, **d: report(phase, cost=form.cost() if phase == "ready" else None, **d), keep_going,
            markers=markers, exclude=set(exclude))
        report("saving", workspace=found["workspace"])
        return _save(form, found, out_dir)
    finally:
        if form is not None:
            form.close()


def _save(form: "DreaminaForm", found: dict, out_dir: Path) -> Generated:
    import hashlib

    tmp = out_dir / "download.part"
    form.download(found["src"], tmp)
    digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
    dest = out_dir / f"{digest[:20]}.mp4"
    tmp.replace(dest)
    return Generated(dest, digest, found["duration"], found["src"], found["workspace"], found["record"],
                     tuple(found["seen"]))


def _session_url(workspace: str) -> str:
    return f"https://dreamina.capcut.com/ai-tool/generate?workspace={workspace}"


def regenerations(specs: list[dict], cdp_url: str = CDP_URL, timeout_s: float = 45) -> list[dict | None]:
    """`_read_regenerations` with a time limit, in a child process: attaching to the person's Edge must
    never hang the studio, and while anything is attached Edge's own dialogs (confirm/alert) on every
    tab are dismissed by the automation. Nothing starts while no Dreamina session tab is open."""
    import json
    import subprocess
    import sys
    import urllib.request

    out: list[dict | None] = [None] * len(specs)
    try:
        with urllib.request.urlopen(f"{cdp_url}/json/list", timeout=3) as r:
            tabs = json.load(r)
    except (OSError, ValueError):
        return out
    if not any("dreamina.capcut.com/ai-tool/generate" in t.get("url", "") for t in tabs):
        return out
    payload = json.dumps({"cdp_url": cdp_url, "specs": [{**s, "known": sorted(s["known"]), "markers": list(s.get("markers") or ())}
                                                        for s in specs]})
    try:
        done = subprocess.run([sys.executable, "-m", "ai_power_social_news_platform.video_maker.watch"],
                              input=payload, capture_output=True, text=True, encoding="utf-8", timeout=timeout_s,
                              cwd=Path(__file__).resolve().parents[2])
    except subprocess.TimeoutExpired:
        log.warning("checking Dreamina for regenerations took over %ss; skipped", timeout_s)
        return out
    if done.returncode != 0:
        log.warning("checking Dreamina for regenerations failed: %s", done.stderr.strip()[-300:])
        return out
    return json.loads(done.stdout)


def _watch_main() -> int:
    """Child process for `regenerations`: specs as JSON on stdin, results as JSON on stdout."""
    import json

    data = json.loads(sys.stdin.read())
    specs = [{**s, "known": set(s["known"]), "markers": tuple(s["markers"])} for s in data["specs"]]
    sys.stdout.write(json.dumps(_read_regenerations(specs, data["cdp_url"])))
    return 0


def _read_regenerations(specs: list[dict], cdp_url: str = CDP_URL) -> list[dict | None]:
    """For each part {workspace, markers, known}: a generation in its Dreamina session newer than the
    ones in `known`, i.e. a Regenerate the person clicked there. The session is found by `workspace`,
    or, for a video made before sessions were recorded, by the part's narration lines on the page.
    Looks only at tabs already open in their Edge, and attaches only when a session tab is open.
    Returns per spec the newest new record (key, state, percent, workspace) if it is generating or
    done; a failed one is not followed. Runs in a child process (see `regenerations`)."""
    import json
    import urllib.request

    out: list[dict | None] = [None] * len(specs)
    try:
        with urllib.request.urlopen(f"{cdp_url}/json/list", timeout=3) as r:
            tabs = json.load(r)
    except (OSError, ValueError):
        return out
    open_ws = {workspace_of(t.get("url", "")) for t in tabs if "dreamina.capcut.com/ai-tool/generate" in t.get("url", "")}
    if not any(s["workspace"] in open_ws if s.get("workspace") else (open_ws and s.get("markers")) for s in specs):
        return out
    from playwright.sync_api import Error, sync_playwright

    norm = lambda t: re.sub(r"\s+", " ", t)
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.connect_over_cdp(cdp_url)
        except Error:
            return out
        pages = [p for c in browser.contexts for p in c.pages if "dreamina.capcut.com/ai-tool/generate" in p.url]
        texts: dict[int, str] = {}

        def text(i: int) -> str:
            if i not in texts:
                try:
                    texts[i] = norm(pages[i].locator("body").inner_text())
                except Exception:
                    texts[i] = ""
            return texts[i]

        for n, spec in enumerate(specs):
            for i, page in enumerate(pages):
                ws = workspace_of(page.url)
                if spec.get("workspace"):
                    if ws != spec["workspace"]:
                        continue
                elif not spec.get("markers") or not all(norm(m) in text(i) for m in spec["markers"]):
                    continue
                new = [r for r in records(page) if r["key"] not in spec["known"]]
                if new and new[-1]["state"] in ("generating", "done"):
                    out[n] = {**new[-1], "workspace": ws}
                    break
    return out


def follow_video(workspace: str, known: set[str], *, out_dir: Path, report, keep_going,
                 cdp_url: str = CDP_URL, timeout_s: float = 3 * 3600, poll_s: float = 5) -> Generated:
    """Follow a generation the person started themselves in one Dreamina session (Regenerate, maybe with
    another model): the newest one there that isn't in `known`. A failed one is reported and waited
    past, since they may click Regenerate again. Saves it when done."""
    import time

    form = DreaminaForm.__new__(DreaminaForm)
    from playwright.sync_api import Error, sync_playwright

    form._pw = sync_playwright().start()
    try:
        try:
            form._browser = form._pw.chromium.connect_over_cdp(cdp_url)
        except Error as e:
            raise EdgeNotOpen("Edge isn't open for automation: double-click open_x_browser.bat first") from e
        pages = [p for c in form._browser.contexts for p in c.pages
                 if workspace_of(p.url) == workspace and "/ai-tool/generate" in p.url]
        if pages:
            form.page = pages[-1]
        else:
            form.page = form._browser.contexts[0].new_page()
            form.page.goto(_session_url(workspace), wait_until="domcontentloaded")
        started, last, beat = time.monotonic(), None, time.monotonic()
        while True:
            if not keep_going():
                raise Cancelled("the story left the video step")
            recs = records(form.page)
            new = [r for r in recs if r["key"] not in known]
            newest = new[-1] if new else None
            state = (newest["state"], newest["percent"], newest["key"]) if newest else ("waiting", None, None)
            if newest and newest["state"] == "done":
                report("saving", workspace=workspace)
                return _save(form, {**newest, "workspace": workspace, "record": newest["key"],
                                    "seen": [r["key"] for r in recs]}, out_dir)
            if state != last or time.monotonic() - beat > 60:   # the heartbeat keeps the job's lease
                phase = {"generating": "generating", "failed": "failed_in_dreamina"}.get(state[0], "waiting_regenerate")
                report(phase, percent=state[1] if phase == "generating" else None, workspace=workspace)
                last, beat = state, time.monotonic()
            if time.monotonic() - started > timeout_s:
                raise DreaminaError("no new video in that Dreamina session for three hours")
            form.page.wait_for_timeout(int(poll_s * 1000))
    finally:
        form.close()

