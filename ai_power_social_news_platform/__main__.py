"""Command-line boundary; no event-specific defaults or business logic."""

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .config import Settings
from .text_summarizer import LLMError, GeminiLLMClient, TextSummarizerAgent, load_news_input, save_result
from .text_summarizer.context_loader import build_context


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI Power Social News Platform - Text Summarizer Agent")
    parser.add_argument("--input", required=True, type=Path, help="Standard news JSON or post-collection JSON")
    parser.add_argument("--topic", help="Required for post collections without topic")
    parser.add_argument("--as-of", help="Source cutoff date/time; required for post collections")
    parser.add_argument("--asset-root", type=Path, help="Base for relative media paths; defaults to input directory")
    parser.add_argument("--env-file", type=Path, help="Explicit two-key local config file; environment takes precedence")
    parser.add_argument("--output-dir", type=Path, help="New directory for this run; existing directories are refused")
    parser.add_argument("--check-input", action="store_true", help="Validate input/context without an API call or output files")
    args = parser.parse_args(argv)
    try:
        prepared = load_news_input(args.input, topic=args.topic, as_of=args.as_of, asset_root=args.asset_root)
        if args.check_input:
            context = build_context(prepared.news)
            print(f"Input/context: OK | facts={len(prepared.news.facts)} posts={len(prepared.news.posts)} "
                  f"assets={len(prepared.news.visual_assets)} context_files={len(context.hashes) - 1}")
            missing = sum(asset.availability == "missing" for asset in prepared.news.visual_assets)
            print(f"Missing local assets: {missing} | No LLM call made.")
            return 0
        settings = Settings.from_env(args.env_file)
        output_dir = args.output_dir or Path("outputs") / (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:8]
        )
        if output_dir.exists():
            raise ValueError("Output directory already exists; choose a new run directory.")
        result = TextSummarizerAgent(GeminiLLMClient(settings)).run(prepared)
        save_result(result, output_dir)
        print(f"Saved: {output_dir.resolve()}")
        print(f"Voiceover words: {result.metadata.word_count} | Human review required; audio duration not verified.")
        if not result.metadata.word_count_in_target:
            print("Word count is outside the 90–180 target; review before use. No automatic rewrite performed.")
        return 0
    except (ValueError, OSError, LLMError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
