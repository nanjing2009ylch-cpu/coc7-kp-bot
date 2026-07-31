from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
