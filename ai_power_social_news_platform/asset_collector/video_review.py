"""The AI watches a video the editor picked and logs what is on screen when.

Gemini gets the video file (uploaded through the Files API, deleted again after
the call) and returns consecutive segments with times, what is shown and what
is said. The writer uses them to say which seconds of each video a shot uses.
The result is stored on the asset with the file's hash, so a video is watched
once. Low media resolution keeps the cost down (about 100 tokens a second of
video instead of about 300); on-screen text is still readable at that size.
"""

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..config import Settings
from ..telemetry import external_call
from ..text_summarizer.llm_client import LLMError, billing_hint

PROMPT = """You are logging footage for the editor of a 30-60 second news video.
Watch the whole video and list consecutive segments that together cover it from start to end,
each roughly 2-8 seconds, cut where the picture or the topic changes.
For each segment give start_s and end_s (seconds from the start of the video), `shows`: what is on
screen, concretely (people, products, interface, charts, on-screen text worth quoting), and `speech`:
what is said in it, briefly, or null if nothing is said. Describe only what is in the video.
Also give a one-sentence `summary` of the whole video.

The video was posted with this text, for context only:
{context}"""


class _Segment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_s: float = Field(ge=0)
    end_s: float = Field(gt=0)
    shows: str = Field(min_length=1)
    speech: str | None = None


class _Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=1)
    segments: list[_Segment] = Field(min_length=1)


@dataclass(frozen=True)
class VideoReview:
    summary: str
    segments: list[dict[str, Any]]
    model: str
    tokens: dict[str, int | None]

    def as_json(self, sha256: str) -> dict[str, Any]:
        return {"sha256": sha256, "model": self.model, "summary": self.summary, "segments": self.segments,
                "tokens": self.tokens, "media_resolution": "low"}


def check_segments(segments: list[_Segment], duration_s: float | None) -> list[dict[str, Any]]:
    """In order, inside the video, each with a positive length. Anything else is an error, not a guess."""
    out, last = [], 0.0
    for seg in sorted(segments, key=lambda s: s.start_s):
        if seg.end_s <= seg.start_s or seg.start_s < last - 0.5:
            raise LLMError("The video review returned overlapping or empty segments.")
        if duration_s is not None and seg.end_s > duration_s + 1.0:
            raise LLMError(f"The video review returned a segment past the end of the video ({seg.end_s} s > {duration_s} s).")
        out.append({"start_s": round(seg.start_s, 1), "end_s": round(seg.end_s, 1), "shows": seg.shows.strip(),
                    "speech": (seg.speech or "").strip() or None})
        last = seg.end_s
    return out


class GeminiVideoReviewer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def review(self, path: Path, mime: str, duration_s: float | None, context: str) -> VideoReview:
        with external_call("Gemini", "watch video") as call:
            try:
                with genai.Client(api_key=self.settings.api_key, http_options=types.HttpOptions(
                        timeout=300_000, retry_options=types.HttpRetryOptions(attempts=3))) as client:
                    uploaded = client.files.upload(file=str(path), config=types.UploadFileConfig(mime_type=mime))
                    try:
                        deadline = time.monotonic() + 300
                        while uploaded.state == types.FileState.PROCESSING:
                            if time.monotonic() > deadline:
                                raise LLMError("Gemini took too long to process the video.")
                            time.sleep(3)
                            uploaded = client.files.get(name=uploaded.name)
                        if uploaded.state != types.FileState.ACTIVE:
                            raise LLMError(f"Gemini could not read the video (state {uploaded.state}).")
                        response = client.models.generate_content(
                            model=self.settings.model,
                            contents=[types.Part.from_uri(file_uri=uploaded.uri, mime_type=uploaded.mime_type or mime),
                                      PROMPT.format(context=context[:1500] or "(none)")],
                            config=types.GenerateContentConfig(
                                response_mime_type="application/json",
                                response_json_schema=_Review.model_json_schema(),
                                media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW,
                                max_output_tokens=16000,
                            ))
                        call.used(response, self.settings.model)
                    finally:
                        try:
                            client.files.delete(name=uploaded.name)
                        except errors.APIError:
                            pass   # Gemini deletes uploaded files after 48 hours anyway
            except errors.APIError as exc:
                raise LLMError(f"Gemini video review failed ({type(exc).__name__}, status={exc.code})"
                               f"{billing_hint(exc.code)}.") from None
            if not response.candidates or response.candidates[0].finish_reason != types.FinishReason.STOP:
                raise LLMError("The video review was not completed.")
            try:
                parsed = _Review.model_validate_json(response.text or "")
            except ValidationError:
                raise LLMError("The video review did not match the required format.") from None
        usage = response.usage_metadata
        tokens = {"prompt": getattr(usage, "prompt_token_count", None),
                  "output": getattr(usage, "candidates_token_count", None),
                  "thinking": getattr(usage, "thoughts_token_count", None)}
        return VideoReview(parsed.summary.strip(), check_segments(parsed.segments, duration_s),
                           response.model_version or self.settings.model, tokens)
