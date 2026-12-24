"""Recording of external calls (telemetry.py), without a database or network."""

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx

from ai_power_social_news_platform.telemetry import external_call, recording


class FakeDb:
    def __init__(self, broken=False):
        self.rows, self.broken = [], broken

    @contextmanager
    def session(self):
        if self.broken:
            raise RuntimeError("relation tool_calls does not exist")
        yield SimpleNamespace(all=lambda name, **row: self.rows.append(row))


class TelemetryTests(unittest.TestCase):
    def test_success_and_failure_are_recorded_under_the_job(self) -> None:
        db = FakeDb()
        with recording(db, 7):
            with external_call("X API", "search"):
                pass
            with self.assertRaises(ValueError), external_call("X API", "search"):
                raise ValueError("HTTP 429")
        self.assertEqual([(r["run_id"], r["error"]) for r in db.rows], [(7, None), (7, "ValueError: HTTP 429")])
        self.assertIsNone(db.rows[0]["input_tokens"])   # not reported is not zero

    def test_timeouts_are_told_apart_from_other_failures(self) -> None:
        from urllib.error import URLError

        class ClientError(RuntimeError):
            """What our own clients raise: the text does not say what went wrong underneath."""

        def fail(exc):
            try:
                raise exc
            except Exception:
                raise ClientError("network error") from None

        db = FakeDb()
        with recording(db, 1):
            for exc in (httpx.ReadTimeout("slow"), URLError(TimeoutError()), URLError(ConnectionRefusedError())):
                with self.assertRaises(ClientError), external_call("X API", "search"):
                    fail(exc)
            for error in ("download failed: ReadTimeout: x", "HTTP 504", "HTTP 403"):   # reported without raising
                with external_call("Page", "fetch") as call:
                    call.error = error
        self.assertEqual([r["timed_out"] for r in db.rows], [True, True, False, True, True, False])
        self.assertTrue(all(r["duration_ms"] >= 0 for r in db.rows))

    def test_nothing_is_recorded_outside_a_job_or_when_cancelled(self) -> None:
        db = FakeDb()
        with recording(db, 1), self.assertRaises(KeyError), external_call("Dreamina", "make video", ignore=(KeyError,)):
            raise KeyError("the person cancelled")
        with external_call("X API", "search"):
            pass
        self.assertEqual(db.rows, [])

    def test_a_recording_problem_never_fails_the_job(self) -> None:
        with self.assertLogs("newsdesk.telemetry", "WARNING"), recording(FakeDb(broken=True), 1):
            with external_call("X API", "search"):
                pass

    def test_tokens_of_a_rejected_gemini_answer_are_kept(self) -> None:
        from google.genai import types

        from ai_power_social_news_platform.text_summarizer import llm_client

        response = types.GenerateContentResponse(
            candidates=[types.Candidate(finish_reason=types.FinishReason.MAX_TOKENS)], model_version="gemini-test",
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=100, tool_use_prompt_token_count=20, candidates_token_count=30, thoughts_token_count=5))
        client = MagicMock()
        client.__enter__.return_value.models.generate_content.return_value = response
        db = FakeDb()
        context = SimpleNamespace(messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "u"}])
        with patch.object(llm_client.genai, "Client", return_value=client), recording(db, 3), \
                self.assertRaises(llm_client.LLMError):
            llm_client.GeminiLLMClient(SimpleNamespace(api_key="k", model="m")).generate(context)
        row = db.rows[0]
        self.assertEqual((row["model"], row["input_tokens"], row["output_tokens"], row["thinking_tokens"]),
                         ("gemini-test", 120, 30, 5))
        self.assertIn("not completed", row["error"])

    def test_a_cited_page_that_refuses_counts_as_a_failed_call(self) -> None:
        from ai_power_social_news_platform.evidence_provider.gemini_verifier import fetch_page

        db = FakeDb()
        client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403)))
        with recording(db, 1), patch("ai_power_social_news_platform.evidence_provider.gemini_verifier.public_http_url",
                                     return_value=True):
            self.assertIsNone(fetch_page("https://example.com/a", client))
        self.assertEqual(db.rows[0]["error"], "HTTP 403")


if __name__ == "__main__":
    unittest.main()
