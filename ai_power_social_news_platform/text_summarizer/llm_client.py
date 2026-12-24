"""The only module that talks to the official LLM SDK (Google Gemini, google-genai)."""

from dataclasses import dataclass

from google import genai
from google.genai import errors, types
from pydantic import ValidationError

from ..config import Settings
from ..telemetry import external_call
from .context_loader import Context
from .schemas import GeneratedContent


class LLMError(RuntimeError):
    """A failed call, refusal, incomplete response or invalid structured result."""


@dataclass(frozen=True)
class LLMReply:
    content: GeneratedContent
    model: str
    response_id: str


def split_messages(messages: list[dict[str, str]]) -> tuple[str, str]:
    """Gemini has one system instruction and no developer role: system + developer go there, user is the content."""
    system = [m["content"] for m in messages if m["role"] in ("system", "developer")]
    user = [m["content"] for m in messages if m["role"] == "user"]
    if len(user) != 1 or len(system) + len(user) != len(messages):
        raise LLMError("Context must hold system/developer messages and exactly one user message.")
    return "\n\n".join(system), user[0]


def billing_hint(code: int | None) -> str:
    """What the person can do about the usual account errors; the server text is never echoed."""
    if code == 402:
        return " (the Gemini project's prepaid credits are used up: top up in Google AI Studio)"
    if code == 429:
        return " (quota or rate limit: check the project's billing and limits in Google AI Studio)"
    return ""


class GeminiLLMClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    def generate(self, context: Context) -> LLMReply:
        system, user = split_messages(context.messages)
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_json_schema=GeneratedContent.model_json_schema(),
            # Thinking tokens count against this limit, so it is well above the ~1k the script needs.
            max_output_tokens=16000,
        )
        with external_call("Gemini", "write") as call:
            try:
                with genai.Client(
                    api_key=self.settings.api_key,
                    http_options=types.HttpOptions(timeout=120_000, retry_options=types.HttpRetryOptions(attempts=3)),
                ) as client:
                    response = client.models.generate_content(model=self.settings.model, contents=user, config=config)
                    call.used(response, self.settings.model)
            except errors.APIError as exc:
                # API exception text can contain request/server details; do not echo it.
                raise LLMError(f"Gemini request failed ({type(exc).__name__}, status={exc.code}){billing_hint(exc.code)}.") from None

            feedback = response.prompt_feedback
            if feedback is not None and feedback.block_reason is not None:
                raise LLMError(f"The model declined this request ({feedback.block_reason}); no successful result was produced.")
            if not response.candidates:
                raise LLMError("Model response contained no candidates.")
            reason = response.candidates[0].finish_reason
            if reason != types.FinishReason.STOP:
                raise LLMError(f"Model response was not completed (finish_reason={reason}).")
            text = response.text
            if not text:
                raise LLMError("Model response did not contain the required structured output.")
            try:
                content = GeneratedContent.model_validate_json(text)
            except ValidationError:
                raise LLMError("Model output did not match the required schema.") from None
            return LLMReply(
                content=content,
                model=response.model_version or self.settings.model,
                response_id=response.response_id or "",
            )
