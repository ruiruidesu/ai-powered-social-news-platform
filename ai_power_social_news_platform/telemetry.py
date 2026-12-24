"""Records each call a job makes to something outside the desk: did it work, and what it used.

A worker wraps a job in ``recording(db, run_id)``; the code that talks to the outside wraps the call in
``external_call(tool, operation)``. One ``tool_calls`` row is written per call, in a transaction of its
own, so a call that failed (or was paid for and then rejected) is still counted when the job rolls back.
Outside a job (the standalone tools, tests) nothing is recorded, and a problem with recording never
fails the job.
"""

import logging
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

log = logging.getLogger("newsdesk.telemetry")
TIMEOUT_TEXT = re.compile(r"timeout|timed out|took too long|\b(?:HTTP |status=)(?:408|504)\b", re.I)
_sink: ContextVar[Callable[[dict[str, Any]], None] | None] = ContextVar("tool_call_sink", default=None)


class ExternalCall:
    """The call in progress. Set `error` when it failed without raising."""

    def __init__(self) -> None:
        self.error: str | None = None
        self.model: str | None = None
        self.started = time.monotonic()
        self.tokens: dict[str, int | None] = {"input": None, "output": None, "thinking": None}

    def used(self, response: Any, model: str) -> None:
        """Keep the token counts Gemini reports. Call it before judging the answer: a rejected answer is billed too."""
        self.model = getattr(response, "model_version", None) or model
        usage = getattr(response, "usage_metadata", None)
        if usage is None:
            return
        prompt = getattr(usage, "prompt_token_count", None)
        searched = getattr(usage, "tool_use_prompt_token_count", None)   # search results fed back to the model
        self.tokens = {"input": None if prompt is None and searched is None else (prompt or 0) + (searched or 0),
                       "output": getattr(usage, "candidates_token_count", None),
                       "thinking": getattr(usage, "thoughts_token_count", None)}


@contextmanager
def external_call(tool: str, operation: str, *, ignore: tuple[type[BaseException], ...] = ()) -> Iterator[ExternalCall]:
    """`ignore`: exceptions that say nothing about the tool (the person cancelled); the call is not recorded."""
    call = ExternalCall()
    try:
        yield call
    except ignore:
        raise
    except Exception as exc:
        call.error = f"{type(exc).__name__}: {exc}"
        _record(tool, operation, call, exc)
        raise
    _record(tool, operation, call)


def _timed_out(error: str | None, exc: BaseException | None) -> bool:
    """Our clients raise their own errors, whose text may not say "timeout"; the original is still in the chain."""
    seen = 0
    while exc is not None and seen < 10:
        reason = getattr(exc, "reason", None)   # urllib keeps the socket's timeout here
        if any(isinstance(e, TimeoutError) or "Timeout" in type(e).__name__ for e in (exc, reason)):
            return True
        exc, seen = exc.__cause__ or exc.__context__, seen + 1
    return error is not None and TIMEOUT_TEXT.search(error) is not None


def _record(tool: str, operation: str, call: ExternalCall, exc: BaseException | None = None) -> None:
    sink = _sink.get()
    if sink is None:
        return
    try:
        sink({"tool": tool, "operation": operation, "error": call.error[:300] if call.error else None,
              "model": call.model, "input_tokens": call.tokens["input"], "output_tokens": call.tokens["output"],
              "thinking_tokens": call.tokens["thinking"], "timed_out": _timed_out(call.error, exc),
              "duration_ms": round((time.monotonic() - call.started) * 1000)})
    except Exception as exc:   # e.g. the database is not migrated yet
        log.warning("could not record a %s call: %s", tool, exc)


@contextmanager
def recording(db: Any, run_id: int) -> Iterator[None]:
    """Record the external calls made inside this block under the job `run_id`."""
    def store(row: dict[str, Any]) -> None:
        with db.session() as s:
            s.all("Q101_insert_tool_call", run_id=run_id, **row)

    token = _sink.set(store)
    try:
        yield
    finally:
        _sink.reset(token)
