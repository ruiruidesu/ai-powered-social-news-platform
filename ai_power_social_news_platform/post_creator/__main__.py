"""Post Creator command line.

    # first: double-click open_x_browser.bat (opens Edge normally with the X profile)
    # and sign in to X there once; keep that window open while publishing.
    # demo: fill the post and upload the video, but do not click Post
    python -m ai_power_social_news_platform.post_creator --draft draft.json --dry-run
    # publish (asks for your approval in the terminal first)
    python -m ai_power_social_news_platform.post_creator --draft draft.json
    # after an uncertain step, once you have checked X yourself
    python -m ai_power_social_news_platform.post_creator --draft draft.json --resolve-posted https://x.com/you/status/123
    python -m ai_power_social_news_platform.post_creator --draft draft.json --resolve-not-posted

draft.json:
    {"social_post_text": "...", "video_path": "video.mp4" or null,
     "original_source_links": ["https://..."], "supporting_evidence_links": ["https://..."]}
"""

import argparse
import json
import sys
from pathlib import Path

from ..contracts import HumanApproval, PublicationDraft, ShortVideo
from .agent import PostCreator
from .publisher import LoginRequired, PublishUncertain, XWebPublisher, reply_texts
from .x_browser import BASE_URL, PlaywrightXDriver


def load_draft(path: Path) -> PublicationDraft:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    video = data.get("video_path")
    if video and not Path(video).is_absolute():
        video = str((path.parent / video).resolve())
    return PublicationDraft(
        social_post_text=data["social_post_text"],
        short_video=ShortVideo(video) if video else None,
        original_source_links=tuple(data.get("original_source_links", [])),
        supporting_evidence_links=tuple(data.get("supporting_evidence_links", [])),
    )


def preview(draft: PublicationDraft, publisher: XWebPublisher) -> str:
    lines = ["", "=" * 60, "MAIN POST:", draft.social_post_text,
             f"VIDEO: {draft.short_video.file_path if draft.short_video else '(none, text only)'}"]
    for number, text in enumerate(reply_texts(draft, publisher.max_replies), 1):
        lines.append(f"REPLY {number}: {text}")
    return "\n".join(lines + ["=" * 60, ""])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AI Power Social News Platform - Post Creator (browser)")
    parser.add_argument("--draft", type=Path, help="Publication draft JSON")
    parser.add_argument("--port", type=int, default=9333, help="Debugging port of the X browser window")
    parser.add_argument("--launch", action="store_true",
                        help="Start a browser from the script instead of connecting to the open X window")
    parser.add_argument("--login", action="store_true", help="(--launch mode) open a script-started browser to sign in")
    parser.add_argument("--dry-run", action="store_true", help="Fill and upload, but never click Post")
    parser.add_argument("--reviewer", help="Your name for the approval record (asked if omitted)")
    parser.add_argument("--resolve-posted", metavar="URL", help="The uncertain step did post; this is its URL")
    parser.add_argument("--resolve-not-posted", action="store_true", help="The uncertain step did not post")
    parser.add_argument("--profile-dir", type=Path, default=Path("state/x_browser_profile"))
    parser.add_argument("--record-dir", type=Path, default=Path("state/publish_log"))
    parser.add_argument("--browser-channel", default="msedge",
                        help="Installed browser to drive: msedge (default on Windows), chrome, or 'bundled'")
    parser.add_argument("--base-url", default=BASE_URL, help=argparse.SUPPRESS)  # tests use a local fake site
    parser.add_argument("--headless", action="store_true", help=argparse.SUPPRESS)  # tests only
    parser.add_argument("--max-replies", type=int, default=3)
    return parser


def main(argv: list[str] | None = None, *, ask=input) -> int:
    args = build_parser().parse_args(argv)
    channel = None if args.browser_channel == "bundled" else args.browser_channel
    cdp_url = None if (args.launch or args.login) else f"http://127.0.0.1:{args.port}"

    def driver():
        return PlaywrightXDriver(args.profile_dir, base_url=args.base_url, channel=channel, pause=ask,
                                 headless=args.headless, cdp_url=cdp_url)

    publisher = XWebPublisher(driver, args.record_dir, max_replies=args.max_replies)
    try:
        if args.login:
            with driver() as browser:
                browser.open_login()
                ask("Sign in to X in the browser window. When your home timeline shows, press Enter here... ")
                browser.ensure_logged_in()
            print("Signed in. The session is saved in the automation browser profile.")
            return 0
        if args.draft is None:
            raise ValueError("--draft is required (or use --login).")
        draft = load_draft(args.draft)
        if args.resolve_posted or args.resolve_not_posted:
            publisher.resolve(draft, args.resolve_posted)
            print("Recorded. Run the same command without --resolve-* to continue.")
            return 0
        publisher.check(draft)
        print(preview(draft, publisher))
        if args.dry_run:
            publisher.rehearse(draft, hold=lambda: ask("DRY RUN: post is filled but NOT sent. Press Enter to close... "))
            print("Dry run finished. Nothing was posted.")
            return 0
        if ask("Type PUBLISH to approve and post this to X: ").strip() != "PUBLISH":
            print("Not approved. Nothing was posted.")
            return 1
        reviewer = args.reviewer or ask("Reviewer name: ").strip()
        result = PostCreator(publisher).run(draft, HumanApproval(True, draft, reviewer))
        print(f"Published: {result.post_url}")
        for number, reply_id in enumerate(result.source_reply_ids, 1):
            print(f"  Reply {number}: post id {reply_id}")
        return 0
    except PublishUncertain as exc:
        print(f"Needs your check: {exc}", file=sys.stderr)
        return 2
    except (LoginRequired, ValueError, OSError, RuntimeError, PermissionError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
