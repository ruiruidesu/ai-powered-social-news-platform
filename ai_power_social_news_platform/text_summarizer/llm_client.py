"""The only module that talks to the official LLM SDK."""

from dataclasses import dataclass

from openai import APIError, OpenAI
from pydantic import ValidationError

from ..config import Settings
from .context_loader import Context
from .schemas import GeneratedContent


class LLMError(RuntimeError):
    """A failed call, refusal, incomplete response or invalid structured result."""


@dataclass(frozen=True)
class LLMReply:
    content: GeneratedContent
    model: str
    response_id: str


class OpenAILLMClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    def generate(self, context: Context) -> LLMReply:
        try:
            with OpenAI(
                api_key=self.settings.api_key, base_url="https://api.openai.com/v1",
                timeout=120.0, max_retries=2,
            ) as client:
                response = client.responses.parse(
                    model=self.settings.model,
                    input=context.messages,
                    text_format=GeneratedContent,
                    max_output_tokens=6000,
                    truncation="disabled",
                    store=False,
                )
        except APIError as exc:
            # API exception text can contain request/server details; do not echo it.
            status = getattr(exc, "status_code", None)
            raise LLMError(f"OpenAI request failed ({type(exc).__name__}, status={status}).") from None
        except ValidationError:
            raise LLMError("Model output did not match the required schema.") from None

        for item in response.output:
            for part in getattr(item, "content", []):
                if getattr(part, "type", None) == "refusal":
                    raise LLMError("The model declined this request; no successful result was produced.")
        if response.status != "completed":
            raise LLMError(f"Model response was not completed (status={response.status}).")
        if response.output_parsed is None:
            raise LLMError("Model response did not contain the required structured output.")
        return LLMReply(content=response.output_parsed, model=response.model, response_id=response.id)
