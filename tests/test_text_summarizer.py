"""Offline contract and integration tests. No real model or network calls."""

import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx2
from google import genai
from google.genai import types
from pydantic import ValidationError

from ai_power_social_news_platform.__main__ import main
from ai_power_social_news_platform.config import Settings
from ai_power_social_news_platform.text_summarizer import (
    GeneratedContent, NewsInput, SummarizerResult, TextSummarizerAgent,
    load_news_input, prepare_news, save_result,
)
from ai_power_social_news_platform.text_summarizer.agent import validate_content
from ai_power_social_news_platform.text_summarizer.context_loader import build_context
from ai_power_social_news_platform.text_summarizer.llm_client import GeminiLLMClient, LLMError, LLMReply
from ai_power_social_news_platform.text_summarizer.output_writer import render_markdown


ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "data" / "posts_eva_yi_xie.json"
TOPIC = "Eva Yi Xie detention and social media reactions"
MODULE = "ai_power_social_news_platform.text_summarizer.llm_client"


def standard_news(topic="A library opens"):
    return {
        "topic": topic, "as_of": "2026-11-23",
        "facts": [{"id": "F1", "text": "A library opened on Monday.",
                   "source_urls": ["https://example.org/library"]}],
    }


def content(source="F1"):
    # Deliberately synthetic, not a generated script for the real sample.
    lines = ["A library opened on Monday.", "People have a new place to read.",
             "The announcement describes the opening.", "What will you read first?"]
    return GeneratedContent(
        story_angle="A new library gives readers a place to gather.",
        voiceover_script=" ".join(lines),
        claim_source_map=[{"claim": lines[0], "source_refs": [source]}],
        visual_plan=[{"spoken_text": line, "suggestion": "Use a clearly labeled simple diagram.",
                      "source_refs": []} for line in lines],
        x_post={"text": "A library just opened. Here is why readers care.", "source_refs": [source]},
        edit_script=[{"voiceover": line, "visual": "Text card with a simple diagram.", "on_screen_text": "",
                      "transition": "cut", "source_refs": []} for line in lines],
    )


class FakeLLM:
    def __init__(self):
        self.contexts = []

    def generate(self, context):
        self.contexts.append(context)
        news = json.loads(context.messages[-1]["content"])
        identifier = (news["facts"] or news["posts"])[0]["id"]
        generated = content(identifier)
        picked = [a for a in news.get("visual_assets", []) if a.get("picked")]
        for n, shot in enumerate(generated.edit_script):   # with picked assets every shot shows one
            if picked:
                asset = picked[n % len(picked)]
                shot.source_refs, shot.visual = [asset["id"]], f"{asset['id']} as supplied"
                if asset["kind"] == "video":
                    shot.clip = {"asset": asset["id"], "start_s": 0.0, "end_s": min(2.0, asset.get("duration_s") or 2.0)}
        generated = GeneratedContent.model_validate(generated.model_dump(mode="json"))
        return LLMReply(generated, "offline-test-model", "offline-test-response")


def sdk_client(handler):
    return genai.Client(
        api_key="offline-test-key",
        http_options=types.HttpOptions(httpx_client=httpx2.Client(transport=httpx2.MockTransport(handler))),
    )


def api_payload(generated=None, finish_reason="STOP", blocked=False):
    """A Gemini generateContent response body."""
    if blocked:
        return {"promptFeedback": {"blockReason": "SAFETY"}, "responseId": "resp_offline_test"}
    return {
        "candidates": [{"content": {"role": "model", "parts": [{"text": (generated or content()).model_dump_json()}]},
                        "finishReason": finish_reason, "index": 0}],
        "modelVersion": "offline-test-model", "responseId": "resp_offline_test",
    }


class InputTests(unittest.TestCase):
    def test_real_sample_preserves_missing_fields_and_provenance(self):
        prepared = load_news_input(SAMPLE, topic=TOPIC, as_of="2026-11-23", asset_root=ROOT)
        raw = json.loads(SAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(prepared.provenance.raw_input, raw)
        self.assertEqual(prepared.news.facts, [])
        self.assertEqual(len(prepared.news.posts), 6)
        self.assertEqual(prepared.news.posts[1].text, raw["data"][1]["text"])
        self.assertIsNone(prepared.news.posts[1].original_id)
        self.assertIsNone(prepared.news.posts[1].source_url)
        self.assertIsNone(prepared.news.posts[1].created_at)
        self.assertEqual(prepared.provenance.source_index["P2"].raw_pointer, "/data/1")
        self.assertEqual(prepared.news.posts[0].url_origin, "constructed")
        self.assertTrue(all(item.availability == "missing" for item in prepared.news.visual_assets))

    def test_collection_requires_explicit_topic_and_cutoff(self):
        for kwargs in ({}, {"topic": TOPIC}, {"as_of": "2026-11-23"}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, "explicit topic and as_of"):
                load_news_input(SAMPLE, **kwargs)

    def test_standard_dict_and_model_produce_same_input(self):
        payload = standard_news()
        original = copy.deepcopy(payload)
        left = prepare_news(payload)
        right = prepare_news(NewsInput.model_validate(payload))
        self.assertEqual(left.news, right.news)
        self.assertEqual(payload, original)
        self.assertEqual(left.provenance.source_index["F1"].raw_pointer, "/facts/0")
        payload["facts"][0]["text"] = "Later caller mutation"
        self.assertNotEqual(left.provenance.raw_input["facts"][0]["text"], payload["facts"][0]["text"])

    def test_bad_contracts_fail_before_generation(self):
        invalid = [[], {}, {"foo": "bar"}, {"topic": "x", "as_of": "2026-11-23"}]
        duplicate = standard_news()
        duplicate["posts"] = [{"id": "F1", "text": "Duplicate ID"}]
        invalid.append(duplicate)
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                prepare_news(payload)

    def test_invalid_time_and_conflicting_override_fail(self):
        for cutoff in ("yesterday", "2026-13-23", "2026-11-23T12:30:00"):
            with self.subTest(cutoff=cutoff), self.assertRaises(ValueError):
                prepare_news({**standard_news(), "as_of": cutoff})
        with self.assertRaisesRegex(ValueError, "conflicts"):
            prepare_news(standard_news(), topic="Different event")

    def test_relative_assets_use_explicit_root_without_changing_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "asset.jpg").write_bytes(b"existence-only test")
            payload = standard_news()
            payload["visual_assets"] = [{"id": "A1", "kind": "image", "local_path": "asset.jpg", "source_refs": ["F1"]}]
            prepared = prepare_news(payload, asset_root=root)
            self.assertEqual(prepared.news.visual_assets[0].availability, "available")
            self.assertEqual(prepared.news.visual_assets[0].local_path, "asset.jpg")


class ContextAndAgentTests(unittest.TestCase):
    def test_context_preserves_documents_and_works_outside_project(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            ctx = build_context(prepare_news(standard_news()).news)
        module_root = ROOT / "ai_power_social_news_platform" / "text_summarizer"
        for relative in ["prompts/system_prompt.md", "prompts/style_profile.md"]:
            original = (module_root / relative).read_bytes().decode("utf-8-sig")
            self.assertTrue(any(original in message["content"] for message in ctx.messages))
        self.assertEqual(ctx.messages[-1]["role"], "user")

    def test_consecutive_runs_do_not_share_event_data(self):
        fake = FakeLLM()
        agent = TextSummarizerAgent(fake)
        first = agent.run(standard_news("Event Alpha"))
        second = agent.run(NewsInput.model_validate(standard_news("Event Beta")))
        self.assertNotIn("Event Alpha", json.dumps(fake.contexts[1].messages))
        self.assertNotEqual(first.provenance.input_sha256, second.provenance.input_sha256)
        self.assertEqual(first.input.topic, "Event Alpha")
        self.assertTrue(second.metadata.requires_human_review)
        self.assertFalse(second.metadata.audio_duration_verified)

    def test_unknown_claim_reference_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown source"):
            validate_content(content("P999"), prepare_news(standard_news()).news)

    def test_unmatched_visual_text_and_missing_asset_rejected(self):
        news = prepare_news(standard_news()).news
        generated = content()
        generated.visual_plan[0].spoken_text = "Words that were never spoken"
        with self.assertRaisesRegex(ValueError, "exact nonempty span"):
            validate_content(generated, news)
        payload = standard_news()
        payload["visual_assets"] = [{"id": "A1", "kind": "image", "availability": "missing"}]
        generated = content()
        generated.visual_plan[0].source_refs = ["A1"]
        with self.assertRaisesRegex(ValueError, "unavailable"):
            validate_content(generated, prepare_news(payload).news)

    def test_x_post_limits(self):
        news = prepare_news(standard_news()).news
        for text, message in (("x" * 281, "280"), ("Read more at https://example.org", "URLs")):
            generated = content()
            generated.x_post.text = text
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                validate_content(generated, news)
        generated = content()
        generated.x_post.source_refs = ["P999"]
        with self.assertRaisesRegex(ValueError, "X post cites"):
            validate_content(generated, news)

    def test_edit_script_must_cover_the_voiceover_in_order(self):
        news = prepare_news(standard_news()).news
        cases = {
            "skipped line": lambda shots: shots.pop(1),
            "reordered": lambda shots: shots.reverse(),
            "missing ending": lambda shots: shots.pop(),
            "invented words": lambda shots: setattr(shots[0], "voiceover", "A library opened on Tuesday."),
        }
        for name, change in cases.items():
            generated = content()
            change(generated.edit_script)
            with self.subTest(name), self.assertRaises(ValueError):
                validate_content(generated, news)
        validate_content(content(), news)

    def test_timeline_is_estimated_from_word_count(self):
        from ai_power_social_news_platform.text_summarizer.agent import estimate_timeline
        shots = estimate_timeline(content())
        self.assertEqual([(s.start_s, s.end_s) for s in shots[:2]], [(0.0, 1.7), (1.7, 4.0)])
        self.assertEqual(shots[-1].voiceover, "What will you read first?")

    def test_schema_rejects_missing_fields_and_wrong_beat_count(self):
        generated = content().model_dump()
        del generated["story_angle"]
        with self.assertRaises(ValidationError):
            GeneratedContent.model_validate(generated)
        generated = content().model_dump()
        generated["visual_plan"] = generated["visual_plan"][:3]
        with self.assertRaises(ValidationError):
            GeneratedContent.model_validate(generated)

    def test_context_limit_does_not_silently_truncate(self):
        payload = standard_news()
        payload["facts"][0]["text"] = "x" * 120_001
        with self.assertRaisesRegex(ValueError, "no material was truncated"):
            build_context(prepare_news(payload).news)

    def test_json_roundtrip_markdown_and_nonoverwriting_export(self):
        result = TextSummarizerAgent(FakeLLM()).run(standard_news())
        with tempfile.TemporaryDirectory() as directory:
            target = save_result(result, Path(directory) / "run")
            restored = SummarizerResult.model_validate_json((target / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(restored, result)
            markdown = render_markdown(result)
            self.assertEqual(markdown.count("### "), 6)
            self.assertIn("| 1 | 0.0–1.7s | A library opened on Monday. |", markdown)
            self.assertIn(result.content.voiceover_script, markdown)
            with self.assertRaises(FileExistsError):
                save_result(result, target)


class ConfigurationTests(unittest.TestCase):
    def test_environment_precedence_and_secret_repr(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("GEMINI_API_KEY=local-test-secret\nGEMINI_MODEL=file-model\n", encoding="utf-8")
            with patch.dict(os.environ, {"GEMINI_MODEL": "env-model"}, clear=True):
                settings = Settings.from_env(path)
            self.assertEqual(settings.model, "env-model")
            self.assertEqual(settings.api_key, "local-test-secret")
            self.assertNotIn("local-test-secret", repr(settings))

    def test_missing_and_bad_config_errors_do_not_echo_secret_values(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "GEMINI_API_KEY"):
            Settings.from_env()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("UNKNOWN=do-not-display\n", encoding="utf-8")
            with self.assertRaises(ValueError) as caught:
                Settings.from_env(path)
            self.assertNotIn("do-not-display", str(caught.exception))


class SDKIntegrationTests(unittest.TestCase):
    def call_with_transport(self, handler):
        client = sdk_client(handler)
        with patch(MODULE + ".genai.Client", return_value=client):
            return GeminiLLMClient(Settings("offline-test-key", "configured-model")).generate(
                build_context(prepare_news(standard_news()).news)
            )

    def test_real_sdk_serializes_schema_and_parses_response(self):
        captured = []
        def handler(request):
            captured.append(request)
            return httpx2.Response(200, json=api_payload())
        reply = self.call_with_transport(handler)
        self.assertIsInstance(reply.content, GeneratedContent)
        self.assertEqual(reply.model, "offline-test-model")
        self.assertEqual(reply.response_id, "resp_offline_test")
        request = captured[0]
        self.assertTrue(request.url.path.endswith("/models/configured-model:generateContent"))
        body = json.loads(request.content)
        config = body["generationConfig"]
        self.assertEqual(config["responseMimeType"], "application/json")
        self.assertEqual(config["responseJsonSchema"]["required"],
                         ["story_angle", "voiceover_script", "claim_source_map", "visual_plan", "x_post", "edit_script"])
        # System prompt and style profile go in the system instruction; only the news JSON is content.
        system = body["systemInstruction"]["parts"][0]["text"]
        self.assertIn("STYLE PROFILE", system)
        self.assertEqual(len(body["contents"]), 1)
        self.assertEqual(json.loads(body["contents"][0]["parts"][0]["text"])["topic"], "A library opens")
        self.assertNotIn("tools", body)

    def test_authentication_failure_is_sanitized(self):
        def handler(request):
            return httpx2.Response(401, json={"error": {"code": 401, "message": "do-not-echo-secret", "status": "UNAUTHENTICATED"}})
        with self.assertRaisesRegex(LLMError, "status=401") as caught:
            self.call_with_transport(handler)
        self.assertNotIn("do-not-echo-secret", str(caught.exception))

    def test_depleted_prepaid_credits_are_explained(self):
        def handler(request):
            return httpx2.Response(402, json={"error": {"code": 402, "message": "do-not-echo", "status": "FAILED_PRECONDITION"}})
        with self.assertRaisesRegex(LLMError, "top up") as caught:
            self.call_with_transport(handler)
        self.assertNotIn("do-not-echo", str(caught.exception))

    def test_refusal_and_incomplete_are_not_success(self):
        for name, payload in (("blocked", api_payload(blocked=True)), ("max_tokens", api_payload(finish_reason="MAX_TOKENS")),
                              ("safety", api_payload(finish_reason="SAFETY"))):
            with self.subTest(name), self.assertRaises(LLMError):
                self.call_with_transport(lambda request: httpx2.Response(200, json=payload))

    def test_cli_sample_to_export_with_real_sdk_and_mock_http(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "result"
            client = sdk_client(lambda request: httpx2.Response(200, json=api_payload(content("P1"))))
            with patch(MODULE + ".genai.Client", return_value=client), patch.dict(
                os.environ, {"GEMINI_API_KEY": "offline-test-key", "GEMINI_MODEL": "configured-model"}, clear=True
            ), contextlib.redirect_stdout(io.StringIO()):
                code = main(["--input", str(SAMPLE), "--topic", TOPIC, "--as-of", "2026-11-23",
                             "--asset-root", str(ROOT), "--output-dir", str(target)])
            self.assertEqual(code, 0)
            result = SummarizerResult.model_validate_json((target / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(result.provenance.raw_input["data"][1]["id"], None)
            self.assertEqual(len(result.input.posts), 6)
            self.assertEqual(result.content.claim_source_map[0].source_refs, ["P1"])
            self.assertTrue((target / "result.md").is_file())

    def test_check_input_needs_no_credentials_and_never_calls_sdk(self):
        with patch(MODULE + ".genai.Client") as constructor, patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(io.StringIO()):
            code = main(["--input", str(SAMPLE), "--topic", TOPIC, "--as-of", "2026-11-23", "--check-input"])
        self.assertEqual(code, 0)
        constructor.assert_not_called()


if __name__ == "__main__":
    unittest.main()
