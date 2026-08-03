from __future__ import annotations

import json
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

from coc7_kp_bot.ai_kp import OpenAICompatNarrator, normalize_openai_chat_endpoint


class AIKPTests(unittest.TestCase):
    def test_normalizes_openai_base_url(self) -> None:
        self.assertEqual(
            normalize_openai_chat_endpoint("https://example.test/api/openai/v1/"),
            "https://example.test/api/openai/v1/chat/completions",
        )

    def test_preserves_complete_chat_url(self) -> None:
        url = "https://example.test/api/openai/v1/chat/completions"
        self.assertEqual(normalize_openai_chat_endpoint(url), url)
        self.assertEqual(OpenAICompatNarrator(url, "model").endpoint, url)

    def test_narrator_retries_429_and_records_request_telemetry(self) -> None:
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self):
                return b'{"choices":[{"message":{"content":"narrated result"}}]}'

        narrator = OpenAICompatNarrator("https://example.test/v1", "model", "key")
        throttled = HTTPError(narrator.endpoint, 429, "rate limited", {}, None)
        with patch(
            "coc7_kp_bot.ai_kp.request.urlopen",
            side_effect=[throttled, FakeResponse()],
        ) as urlopen, patch("coc7_kp_bot.ai_kp.time.sleep") as sleep:
            content = narrator._request_completion(
                [{"role": "user", "content": "test"}],
                temperature=0.1,
                max_tokens=20,
            )

        self.assertEqual(content, "narrated result")
        self.assertTrue(narrator.last_request_ok)
        self.assertEqual(narrator.last_error, "")
        self.assertEqual(narrator.last_attempts, 2)
        self.assertGreaterEqual(narrator.last_latency_ms, 0)
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(2.0)

    def test_reasoning_only_response_retries_with_more_budget_without_leaking_reasoning(self) -> None:
        class FakeResponse:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self):
                return self.payload

        reasoning_only = (
            b'{"choices":[{"finish_reason":"length",'
            b'"message":{"content":"","reasoning_content":"hidden chain"}}]}'
        )
        final_content = b'{"choices":[{"finish_reason":"stop","message":{"content":"final prose"}}]}'
        narrator = OpenAICompatNarrator("https://example.test/v1", "model", "key")
        with patch(
            "coc7_kp_bot.ai_kp.request.urlopen",
            side_effect=[FakeResponse(reasoning_only), FakeResponse(final_content)],
        ) as urlopen:
            content = narrator._request_completion(
                [{"role": "user", "content": "test"}],
                temperature=0.1,
                max_tokens=20,
            )

        self.assertEqual(content, "final prose")
        self.assertNotIn("hidden chain", content)
        self.assertTrue(narrator.last_request_ok)
        self.assertEqual(urlopen.call_count, 2)
        first_payload = json.loads(urlopen.call_args_list[0].args[0].data.decode("utf-8"))
        second_payload = json.loads(urlopen.call_args_list[1].args[0].data.decode("utf-8"))
        self.assertGreater(second_payload["max_tokens"], first_payload["max_tokens"])


if __name__ == "__main__":
    unittest.main()
