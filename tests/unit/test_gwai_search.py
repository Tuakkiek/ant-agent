import unittest
from dataclasses import replace
from unittest.mock import Mock, patch
import os

from tests.unit.test_ai_router import create, gateway, gateway_search
from tests.unit.test_engine import cfg, response
from tests.unit.test_media import TEST_ENV
from app.core.config import Settings
from app.integrations.gwai import GWAI
from app.common.exceptions import AIError


class SearchTests(unittest.TestCase):
    def test_research_entirely_on_gateway(self):
        config = replace(cfg(), gwai_api_key="test", search_enabled=True, catalog_mode="disabled")
        block = {"type": "tool_use", "id": "research-1", "name": "research_product",
                 "input": {"query": "Python downloads"}}
        client, bodies, fallback, _ = create([
            gateway(blocks=[block], stop="tool_use"), gateway_search(), gateway("Summary")], config=config)
        observed = []
        answer = client.chat([], "Research", observe=observed.append)
        self.assertEqual(answer.provider, "gwai")
        self.assertIn("https://www.python.org/downloads/", answer.text)
        self.assertEqual(fallback, [])
        self.assertEqual([b["model"] for b in bodies], [config.gwai_model] * 3)
        self.assertEqual([m["web_search_requests"] for m in observed], [0, 1, 0])
        self.assertEqual(client.verified[(config.gwai_model, "web_search")][1], "supported")

    def test_failed_search_evidence_falls_back_with_usage(self):
        for reply, reason in [
            (gateway('A claimed search with https://example.com'), "web_search_not_executed"),
            (gateway(usage={"input_tokens": 5, "output_tokens": 5,
                           "server_tool_use": {"web_search_requests": 1}}), "web_search_missing_sources"),
            (gateway(blocks=[{"type": "web_search_tool_result", "tool_use_id": "x",
                              "content": {"type": "web_search_tool_result_error", "error_code": "unavailable"}}]),
             "web_search_failed")]:
            with self.subTest(reason=reason):
                client, bodies, fallback, _ = create([reply], [response({"content": "fallback"})])
                observed = []
                client.complete([{"role": "user", "content": "public"}], False,
                                [{"type": "openrouter:web_search"}], Mock(), observed.append)
                self.assertEqual((len(bodies), len(fallback)), (1, 1))
                self.assertEqual(observed[-1]["fallback_reason"], reason)
                self.assertIsNotNone(observed[0]["prompt_tokens"])
                self.assertEqual(client.breaker.failures, 0)

    def test_citations_and_reported_search_usage(self):
        reply = gateway_search().json()
        reply["usage"]["server_tool_use"] = {"web_search_requests": 2}
        normalized = GWAI.normalize(reply)
        self.assertEqual(normalized["usage"]["server_tool_use_details"]["web_search_requests"], 2)
        self.assertTrue(normalized["choices"][0]["message"]["annotations"])

    def test_native_tool_settings_from_env(self):
        with patch.dict(os.environ, {**TEST_ENV, "GWAI_WEB_SEARCH_TOOL": "web_search_20250305",
                                    "GWAI_WEB_SEARCH_MAX_USES": "2"}, clear=True):
            config = replace(Settings.load(), gwai_api_key="test")
        client, bodies, _, _ = create([gateway_search()], config=config)
        client.complete([{"role": "user", "content": "public"}], True,
                        [{"type": "openrouter:web_search"}], Mock(), None)
        self.assertEqual(bodies[0]["tools"][0]["max_uses"], 2)

    def test_search_fallback_respects_budget(self):
        client, _, fallback, _ = create([gateway("No search")])
        book = Mock(side_effect=[None, AIError("job_budget")])
        with self.assertRaisesRegex(AIError, "job_budget"):
            client.complete([{"role": "user", "content": "public"}], False,
                            [{"type": "openrouter:web_search"}], book, None)
        self.assertEqual(fallback, [])
