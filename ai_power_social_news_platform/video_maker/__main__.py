"""Fill Dreamina's AI Video form for a story, in your own Edge window.

    # first: double-click open_x_browser.bat and sign in to Dreamina there once
    # fill the form (settings, references, prompt), then stop: nothing is generated, no credits spent
    python -m ai_power_social_news_platform.video_maker --story 1
    # same, then show the credit cost and click Generate after you type yes
    # (only for a story whose drafts you confirmed: status rendering)
    # --approve-credits 624: approved ahead (e.g. in chat); generates only if the page asks exactly that
    python -m ai_power_social_news_platform.video_maker --story 1 --generate
    # print the prompt and references only, without touching the browser
    python -m ai_power_social_news_platform.video_maker --story 1 --show

Reads the story's edit script and picked assets from the Desk API (NEWSDESK_API_URL, default 127.0.0.1:8000).
"""

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

from ..asset_collector.gather import ASSET_ROOT
from .dreamina import DreaminaError, DreaminaForm, EdgeNotOpen, Settings, build_plans, find_ffmpeg, prepare_files

OUT_DIR = Path(__file__).resolve().parents[2] / "outputs" / "dreamina"


def get(api: str, path: str) -> dict:
    with urllib.request.urlopen(api.rstrip("/") + path, timeout=20) as r:
        return json.load(r)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m ai_power_social_news_platform.video_maker", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--story", type=int, required=True)
    p.add_argument("--api", default=os.environ.get("NEWSDESK_API_URL", "http://127.0.0.1:8000"))
    p.add_argument("--model", default=Settings.model)
    p.add_argument("--ratio", default=Settings.ratio)
    p.add_argument("--resolution", default=Settings.resolution)
    p.add_argument("--duration", type=int, help="seconds (default: the edit script's length, at most 30)")
    p.add_argument("--part", type=int, default=1,
                   help="a script over 30 s is made as several Dreamina videos: which one to fill (default 1)")
    p.add_argument("--ffmpeg", default=os.environ.get("FFMPEG"), help="path to ffmpeg.exe (default: FFMPEG or PATH)")
    p.add_argument("--show", action="store_true", help="print the plan only")
    p.add_argument("--generate", action="store_true", help="click Generate after you confirm the credit cost")
    p.add_argument("--approve-credits", type=int, metavar="N",
                   help="with --generate: the cost you already approved; generates without asking only if "
                        "the page shows exactly N credits, and stops otherwise")
    a = p.parse_args(argv)

    story = get(a.api, f"/api/stories/{a.story}")
    drafts = get(a.api, f"/api/stories/{a.story}/drafts")
    edit = (drafts.get("artifacts") or {}).get("edit_script")
    if not edit:
        print(f"story {a.story} has no edit script yet", file=sys.stderr)
        return 2
    assets = get(a.api, f"/api/stories/{a.story}/assets")["items"]
    plans = build_plans(edit, assets, ASSET_ROOT)
    if not 1 <= a.part <= len(plans):
        print(f"the script is made as {len(plans)} Dreamina video(s); --part must be 1..{len(plans)}", file=sys.stderr)
        return 2
    if a.duration and len(plans) > 1:
        print("--duration only applies to a script made as one video", file=sys.stderr)
        return 2
    plan = plans[a.part - 1]
    settings = Settings(a.model, plan.settings.mode, a.ratio, a.resolution, a.duration or plan.settings.duration_s)
    plan = build_plans(edit, assets, ASSET_ROOT, settings)[a.part - 1]
    print(f"Story {a.story}: {story['title']} ({story['status']})")
    if len(plans) > 1:
        print(f"Part {a.part} of {len(plans)} (" + ", ".join(f"{p.settings.duration_s}s" for p in plans) +
              "): fill and generate each part, then join them (the writer's studio does this for you)")
    print(f"Settings: {settings.model} · {settings.mode} · {settings.ratio} {settings.resolution} · {settings.duration_s}s")
    print("Prompt:\n" + plan.prompt_text())
    if a.show:
        print("References: " + ", ".join(r.name for r in plan.references))
        return 0
    try:
        plan = prepare_files(plan, find_ffmpeg(a.ffmpeg), OUT_DIR / f"story-{a.story}")
    except DreaminaError as e:
        print(f"Stopped: {e}", file=sys.stderr)
        return 1
    for r in plan.references:
        print(f"  {r.name}: {r.path.name}" + (f" ({r.note})" if r.note else ""))
    if a.generate and story["status"] != "rendering":
        print(f"Not generating: the story is {story['status']}. Confirm the drafts first "
              "(Confirm script, start creation), then run with --generate again.", file=sys.stderr)
        return 2

    try:
        form = DreaminaForm()
    except EdgeNotOpen as e:
        print(e, file=sys.stderr)
        return 2
    try:
        form.fill(plan)
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        shot = OUT_DIR / f"story-{a.story}-form.png"
        form.screenshot(shot)
        cost = form.cost()
        print(f"\nThe form is filled in your Edge (screenshot: {shot}). Generating costs {cost} credits.")
        if not a.generate:
            print("Nothing generated. Check the form there; run with --generate to click Generate.")
            return 0
        if a.approve_credits is not None:
            if cost != str(a.approve_credits):
                print(f"Not generated: the page asks {cost} credits, not the {a.approve_credits} you approved.")
                return 1
        elif input(f"Type yes to spend {cost} credits and generate: ").strip().lower() != "yes":
            print("Not generated.")
            return 1
        form.generate()
        print("Generate clicked. The video appears in Dreamina when it is done.")
        return 0
    except DreaminaError as e:
        print(f"Stopped: {e}", file=sys.stderr)
        return 1
    finally:
        form.close()


if __name__ == "__main__":
    sys.exit(main())
