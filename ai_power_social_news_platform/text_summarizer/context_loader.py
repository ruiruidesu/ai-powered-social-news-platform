"""Preserve source documents and add only explicit integration instructions."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from .schemas import NewsInput


TRANSPORT_INSTRUCTIONS = """Integration contract for Text Summarizer Agent:
The original task and style rules above remain authoritative for content.
Only the response serialization changes: return the sections through the
provided JSON schema, not Markdown. Python renders the Markdown sections for
human review. story_angle is Story Angle; voiceover_script is ONLY
spoken words; claim_source_map is the claim/source table; visual_plan contains
4-6 beats. Do not add other content, scores, or methodology.
Use exact input fact/post IDs or provided URLs in claim_source_map.source_refs.
For visual_plan, source_refs may also contain input asset IDs; use an empty list
for a simple explanatory diagram. Each spoken_text must be an exact, nonempty
substring of voiceover_script. Clearly describe proposed diagrams as diagrams.
No image/video bytes are supplied:
even available paths are metadata only, not evidence that you have viewed them.
Use only provided descriptions and text; do not invent what an image contains.
x_post is the X Post and edit_script is the Video Edit Script described in the
ADDITIONAL DELIVERABLES document; each edit_script voiceover must be an exact
span of voiceover_script, and the spans in order must cover all of it.
"""


@dataclass(frozen=True)
class Context:
    messages: list[dict[str, str]]
    hashes: dict[str, str]


def build_context(news: NewsInput, root: Path | None = None) -> Context:
    root = Path(root) if root is not None else Path(__file__).parent
    paths = [
        "prompts/system_prompt.md", "prompts/style_profile.md", "prompts/x_post_and_edit_script.md",
    ]
    documents, hashes = {}, {}
    for relative in paths:
        data = (root / relative).read_bytes()
        documents[relative] = data.decode("utf-8-sig")
        if not documents[relative].strip():
            raise ValueError(f"Empty context file: {relative}")
        hashes[relative] = hashlib.sha256(data).hexdigest()
    hashes["transport_instructions"] = hashlib.sha256(TRANSPORT_INSTRUCTIONS.encode()).hexdigest()
    messages = [
        {"role": "system", "content": documents[paths[0]] + "\n\n" + TRANSPORT_INSTRUCTIONS},
        {"role": "developer", "content": "STYLE PROFILE (reusable):\n" + documents[paths[1]]},
        {"role": "developer", "content": "ADDITIONAL DELIVERABLES:\n" + documents[paths[2]]},
        {"role": "user", "content": json.dumps(news.model_dump(mode="json"), ensure_ascii=False, allow_nan=False)},
    ]
    # A predictable size guard, not a tokenizer or a claim about a model's limits.
    if sum(len(message["content"]) for message in messages) > 120_000:
        raise ValueError("Context exceeds the MVP limit of 120,000 characters; no material was truncated.")
    return Context(messages=messages, hashes=hashes)
