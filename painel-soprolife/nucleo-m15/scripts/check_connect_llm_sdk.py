#!/usr/bin/env python3
"""Smoke test for the pinned Anthropic SDK. Every HTTP response is synthetic."""

import json
import os
import unittest
from importlib.metadata import version
from unittest.mock import patch

import anthropic
import httpx2

SDK_VERSION = "2.14.0"
MODEL = "claude-haiku-5-5"
BASE = "https://api.anthropic.com"  # MockTransport and blocked sockets prevent egress.
KEY = "fixture-not-a-credential"
SELECTION = {"trechos": ["kb:sintetico@1"], "fatos": []}
RESPONSE = {
    "id": "msg_fixture", "type": "message", "role": "assistant", "model": MODEL,
    "content": [{"type": "text", "text": json.dumps(SELECTION)}],
    "stop_reason": "end_turn", "stop_sequence": None,
    "usage": {"input_tokens": 20, "output_tokens": 12},
}


class SdkRehearsal(unittest.TestCase):
    def setUp(self):
        self.assertEqual(version("anthropic"), SDK_VERSION)
        self.requests = 0
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("DNS forbidden")))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("socket forbidden")))
        self.enterContext(patch("socket.socket.connect_ex", side_effect=AssertionError("socket forbidden")))

    def compose(self, reply):
        def handle(request):
            self.requests += 1
            self.assertEqual(str(request.url), BASE + "/v1/messages")
            self.assertEqual(request.headers.get("Authorization"), "Bearer " + KEY)
            body = json.loads(request.content)
            self.assertEqual(body, {
                "model": MODEL, "max_tokens": 32, "system": "Selecione apenas identificadores.",
                "messages": [{"role": "user", "content": "kb:sintetico@1"}],
            })
            return reply(request)

        with httpx2.Client(transport=httpx2.MockTransport(handle), trust_env=False,
                           follow_redirects=False) as transport:
            with anthropic.Anthropic(api_key=KEY, base_url=BASE, http_client=transport,
                                    timeout=2.0, max_retries=0) as client:
                return client.messages.create(
                    model=MODEL, max_tokens=32, system="Selecione apenas identificadores.",
                    messages=[{"role": "user", "content": "kb:sintetico@1"}],
                )

    def test_messages_and_usage(self):
        result = self.compose(lambda _: httpx2.Response(200, json=RESPONSE))
        self.assertEqual(json.loads(result.content[0].text), SELECTION)
        self.assertEqual((result.usage.input_tokens, result.usage.output_tokens), (20, 12))
        self.assertEqual(self.requests, 1)

    def test_provider_rejections_are_not_retried_by_the_sdk(self):
        cases = {
            401: anthropic.AuthenticationError, 429: anthropic.RateLimitError,
            529: anthropic.InternalServerError,
        }
        for status, exception in cases.items():
            with self.subTest(status=status), self.assertRaises(exception):
                self.compose(lambda _: httpx2.Response(status, json={"error": {"message": "fixture"}}))
        self.assertEqual(self.requests, len(cases))

    def test_timeout_is_reported_once(self):
        def late(request):
            raise httpx2.ReadTimeout("fixture", request=request)

        with self.assertRaises(anthropic.APITimeoutError):
            self.compose(late)
        self.assertEqual(self.requests, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
