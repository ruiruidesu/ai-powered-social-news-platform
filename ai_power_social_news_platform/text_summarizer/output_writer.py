"""Serialize for Python consumers and render the original human review format."""

from pathlib import Path

from .schemas import SummarizerResult


def _cell(value: str) -> str:
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\r", "").replace("\n", "<br>")


def render_markdown(result: SummarizerResult) -> str:
    content = result.content
    lines = [
        "### Story Angle", "", content.story_angle, "",
        "### Voiceover Script", "", content.voiceover_script, "",
        "### Claim & Source Map", "", "| Spoken claim | Source URL or fact/post ID |",
        "| --- | --- |",
    ]
    for row in content.claim_source_map:
        lines.append(f"| {_cell(row.claim)} | {_cell(', '.join(row.source_refs))} |")
    lines.extend(["", "### Visual Plan", ""])
    for number, beat in enumerate(content.visual_plan, 1):
        refs = f" (Sources: {', '.join(beat.source_refs)})" if beat.source_refs else ""
        lines.append(f"{number}. {beat.spoken_text} — {beat.suggestion}{refs}")
    post = content.x_post
    lines.extend(["", "### X Post", "", post.text, "",
                  f"({len(post.text)}/280 characters · Sources: {', '.join(post.source_refs)})"])
    lines.extend(["", "### Video Edit Script", "",
                  "Vertical 9:16. Times are estimated from word count (3 words/s); the recorded audio sets the final cut.", "",
                  "| # | Time | Voiceover | Visual | On-screen text | Transition | Sources |",
                  "| --- | --- | --- | --- | --- | --- | --- |"])
    for number, shot in enumerate(result.video_edit_script, 1):
        lines.append(f"| {number} | {shot.start_s:.1f}–{shot.end_s:.1f}s | {_cell(shot.voiceover)} | {_cell(shot.visual)} | "
                     f"{_cell(shot.on_screen_text)} | {_cell(shot.transition)} | {_cell(', '.join(shot.source_refs))} |")
    return "\n".join(lines) + "\n"


def save_result(result: SummarizerResult, output_dir: str | Path) -> Path:
    """Create a fresh run folder; never overwrite a prior run or input file."""
    directory = Path(output_dir)
    json_text = result.model_dump_json(indent=2)
    markdown = render_markdown(result)
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "result.json").write_text(json_text + "\n", encoding="utf-8")
    (directory / "result.md").write_text(markdown, encoding="utf-8")
    return directory
