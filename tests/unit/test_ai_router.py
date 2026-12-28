import copy
from dataclasses import replace
import io
import json
import os
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import requests

from app import main
from app.core import lifespan as app_lifespan
from app.modules.ai.provider_router import ProviderRouter, CircuitBreaker
from app.integrations.gwai import GWAI
from app.common.exceptions import AIError
from app.modules.ai.legacy_service import OpenRouter, parse_object
from scripts import verify_gwai
from tests.unit.test_engine import cfg, response, tool
from tests.unit.test_media import TEST_ENV


def gateway(text="GWAI OK", blocks=None, stop="end_turn", usage=None):
    r = Mock(status_code=200)
    r.json.return_value = {"id": "msg-test", "type": "message", "model": "gemini-4-hydrogen",
                           "content": blocks if blocks is not None else [{"type": "text", "text": text}],
                           "stop_reason": stop, "usage": usage or {"input_tokens": 8, "output_tokens": 3, "credits": 2}}
    return r


def gateway_search(text='{"summary":"Public specifications","needs_verification":false}'):
    return gateway(blocks=[
        {"type": "server_tool_use", "id": "srv-1", "name": "web_search", "input": {"query": "Python"}},
        {"type": "web_search_tool_result", "tool_use_id": "srv-1", "content": [
            {"type": "web_search_result", "url": "https://www.python.org/downloads/", "title": "Python"}]},
        {"type": "text", "text": text, "citations": [
            {"type": "web_search_result_location", "url": "https://www.python.org/downloads/"}]}])


def create(gw_responses=(), or_responses=(), warm=True, config=None):
    config = config or replace(cfg(), gwai_api_key="gwai-test-key", search_enabled=False, catalog_mode="disabled")
    gs, osession = Mock(), Mock()
    gbodies, obodies = [], []
    def sequence(responses, bodies):
        iterator = iter(responses)
        def post(*args, **kwargs):
            bodies.append(copy.deepcopy(kwargs["json"]))
            value = next(iterator)
            if isinstance(value, Exception):
                raise value
            return value
        return post
    gs.post.side_effect = sequence(gw_responses, gbodies)
    osession.post.side_effect = sequence(or_responses, obodies)
    now = [1000.0]
    client = ProviderRouter(config, GWAI(config, gs), OpenRouter(config, osession), lambda: now[0])
    if warm:
        for feature in ("text", "vision", "tools", "json", "structured_output"):
            client.verified[(config.gwai_model, feature)] = (now[0], "supported")
    return client, gbodies, obodies, now


class GatewayTests(unittest.TestCase):
    def test_headers_models_history_and_cost(self):
        client, bodies, fallback, _ = create([gateway()])
        observed = []
        answer = client.chat([{"role": "user", "content": "trước"}, {"role": "assistant", "content": "đáp"}],
                             "sau", observe=observed.append)
        self.assertEqual(answer.text, "GWAI OK")
        self.assertEqual((answer.provider, answer.cost, answer.cost_unit), ("gwai", 2, "GWAI_CREDIT"))
        self.assertEqual(fallback, [])
        post = client.gwai.session.post.call_args
        self.assertEqual(post.args[0], "https://1gw.gwai.cloud/v1/messages")
        self.assertEqual(post.kwargs["headers"], {"x-api-key": "gwai-test-key", "anthropic-version": "2023-06-01", "content-type": "application/json"})
        self.assertFalse(post.kwargs["allow_redirects"])
        self.assertEqual(bodies[0]["model"], "gemini-4-hydrogen")
        self.assertEqual([m["role"] for m in bodies[0]["messages"]], ["user", "assistant", "user"])
        self.assertIn("system", bodies[0])
        self.assertNotIn("reasoning", bodies[0])
        self.assertNotIn("provider", bodies[0])

    def test_all_task_levels_use_hydrogen_and_one_token_budget(self):
        config = replace(cfg(), gwai_api_key="gwai-test-key", gwai_max_tokens=3072)
        client, bodies, fallback, _ = create([gateway(), gateway()], config=config)
        observed = []
        for advanced in (False, True):
            client.complete([{"role": "user", "content": "hello"}], advanced, None, Mock(), observed.append)
        self.assertEqual([body["model"] for body in bodies], ["gemini-4-hydrogen"] * 2)
        self.assertEqual([body["max_tokens"] for body in bodies], [3072] * 2)
        self.assertEqual([meta["model"] for meta in observed], ["gemini-4-hydrogen"] * 2)
        self.assertEqual(fallback, [])

    def test_configured_model_is_shared_by_probes_and_all_task_levels(self):
        from app.core.config import Settings
        with patch.dict(os.environ, {**TEST_ENV, "GWAI_API_KEY": "gwai-test-key",
                                     "GWAI_MODEL": " custom-gateway-model "}, clear=True):
            config = Settings.load()
        replies = [gateway('{"ant_ok":true}'), gateway(), gateway()]
        for reply in replies:
            reply.json.return_value["model"] = config.gwai_model
        client, bodies, fallback, _ = create(replies, config=config, warm=False)
        observed = []
        for advanced in (False, True):
            client.complete([{"role": "user", "content": "hello"}], advanced, None, Mock(), observed.append)
        self.assertEqual([body["model"] for body in bodies], ["custom-gateway-model"] * 3)
        self.assertEqual([meta["model"] for meta in observed], ["custom-gateway-model"] * 3)
        self.assertEqual(fallback, [])
        self.assertEqual(list(client.status()["primary"]["capabilities"]), ["custom-gateway-model"])

    def test_unknown_gateway_cost_is_not_usd_or_estimated_credit(self):
        client, _, _, _ = create([gateway(usage={"input_tokens": 8, "output_tokens": 3, "cost": .2})])
        answer = client.chat([], "hello")
        self.assertEqual((answer.cost, answer.cost_unit), (.2, "GWAI_UNKNOWN"))
        client, _, _, _ = create([gateway(usage={"input_tokens": 8, "output_tokens": 3})])
        self.assertIsNone(client.chat([], "hello").cost)

    def test_cache_token_buckets(self):
        data = GWAI.normalize(gateway(usage={"input_tokens": 8, "cache_read_input_tokens": 10,
                                           "cache_creation_input_tokens": 4, "output_tokens": 3}).json())
        self.assertEqual(data["usage"]["prompt_tokens"], 22)

    def test_two_images_in_same_anthropic_request(self):
        visual = {"brand": "vivo", "model": "X100s", "color": "đen", "ram_gb": None, "storage_gb": None,
                  "possible_models": ["X100s"], "evidence": ["logo"], "requires_verification": False}
        client, bodies, fallback, _ = create([gateway(json.dumps(visual))])
        with patch("app.modules.ai.legacy_service.download_image", side_effect=["data:image/jpeg;base64,AQ==", "data:image/jpeg;base64,Ag=="]):
            answer = client.chat([], "album", photo_urls=["https://res.cloudinary.com/1", "https://res.cloudinary.com/2"])
        blocks = bodies[0]["messages"][-1]["content"]
        self.assertEqual([b["source"]["data"] for b in blocks if b["type"] == "image"], ["AQ==", "Ag=="])
        self.assertIn("X100s", answer.text)
        self.assertEqual(fallback, [])

    def test_function_call_and_tool_result_conversion(self):
        config = replace(cfg(), gwai_api_key="gwai-test-key", search_enabled=False)
        call = {"type": "tool_use", "id": "ant-1", "name": "preview_price_update",
                "input": {"model": "Redmi K90", "ram_gb": 12, "storage_gb": 256, "new_price_vnd": 8790000}}
        client, bodies, fallback, _ = create([gateway(blocks=[call], stop="tool_use"), gateway("Đã giả lập")], config=config)
        answer = client.chat([], "giả lập giá")
        self.assertIn("MOCK", answer.text)
        self.assertEqual(fallback, [])
        self.assertIn("input_schema", bodies[0]["tools"][0])
        assistant, result = bodies[1]["messages"][-2:]
        self.assertEqual(assistant["content"][0], call)
        self.assertEqual(result["content"][0]["tool_use_id"], "ant-1")
        self.assertFalse(json.loads(result["content"][0]["content"])["committed"])

    def test_signed_thinking_roundtrip_stays_with_gwai(self):
        config = replace(cfg(), gwai_api_key="gwai-test-key", search_enabled=False)
        thinking = {"type": "thinking", "thinking": "synthetic reasoning", "signature": "opaque123456789012345"}
        call = {"type": "tool_use", "id": "signed-1", "name": "get_product_price",
                "input": {"model": "Redmi K90", "ram_gb": 12, "storage_gb": 256}}
        for fail in (False, True):
            with self.subTest(fallback=fail):
                client, bodies, fallback, _ = create([gateway(blocks=[thinking, call], stop="tool_use"),
                                                      requests.Timeout() if fail else gateway("ok")],
                                                     [response({"content": "ok"})] if fail else [], config=config)
                client.chat([], "giá")
                self.assertEqual(bodies[1]["messages"][-2]["content"][0], thinking)
                if fail:
                    self.assertNotIn("_gwai_content", json.dumps(fallback))
                    self.assertNotIn(thinking["signature"], json.dumps(fallback))

    def test_structured_output_mapping_and_validation(self):
        fmt = {"type": "json_schema", "json_schema": {"name": "test", "schema": {
            "type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}}}
        client, bodies, fallback, _ = create([gateway('{"ok":true}')])
        client.complete([{"role": "user", "content": "JSON"}], False, None, Mock(), None, response_format=fmt)
        self.assertEqual(bodies[0]["output_config"]["format"]["schema"], fmt["json_schema"]["schema"])
        self.assertEqual(fallback, [])
        client, _, fallback, _ = create([gateway('{"ok":"wrong"}')], [response({"content": '{"ok":true}'})])
        meta = []
        client.complete([{"role": "user", "content": "JSON"}], False, None, Mock(), meta.append, response_format=fmt)
        self.assertEqual(meta[-1]["fallback_reason"], "invalid_structured_output")
        self.assertEqual(fallback[0]["response_format"], fmt)

    def test_json_object_mode_uses_gwai_and_validates_json(self):
        client, bodies, fallback, _ = create([gateway('{"ok":true}')])
        observed = []
        client.complete([{"role": "user", "content": "JSON"}], False, None, Mock(), observed.append,
                        response_format={"type": "json_object"})
        self.assertEqual(fallback, [])
        self.assertIn("JSON object", bodies[0]["system"])
        self.assertEqual(observed[-1]["provider"], "gwai")
        client, _, fallback, _ = create([gateway('not JSON')], [response({"content": '{"ok":true}'})])
        client.complete([{"role": "user", "content": "JSON"}], False, None, Mock(), None,
                        response_format={"type": "json_object"})
        self.assertEqual(len(fallback), 1)

    def test_text_and_history_secrets_redacted_on_both_providers(self):
        client, bodies, fallback, _ = create([requests.Timeout()], [response({"content": "ok"})])
        client.chat([{"role": "user", "content": "password=abc123 imei=123456789012345 jane@example.com"}],
                    "token=private ADMIN gwai-test-key fake Bearer admin-secret")
        for body in [*bodies, *fallback]:
            raw = json.dumps(body)
            for secret in ("abc123", "123456789012345", "jane@example.com", "admin-secret", "gwai-test-key"):
                self.assertNotIn(secret, raw)

    def test_json_credentials_are_redacted_without_breaking_tool_json(self):
        client, bodies, _, _ = create([gateway()])
        client.chat([{"role": "user", "content": '{"password":"hidden-pass","api_key":"unknown-key","email":"jane@example.com"}'}],
                    "giá 8790000")
        history = bodies[0]["messages"][0]["content"][0]["text"]
        obj = json.loads(history)
        self.assertEqual(obj, {"password": "[REDACTED]", "api_key": "[REDACTED]", "email": "[REDACTED]"})
        self.assertIn("8790000", json.dumps(bodies))


class FailoverTests(unittest.TestCase):
    def test_gateway_failure_preserves_both_openrouter_tiers(self):
        for advanced in (False, True):
            with self.subTest(advanced=advanced):
                client, bodies, fallback, _ = create([requests.Timeout()], [response({"content": "ok"})])
                observed = []
                client.complete([{"role": "user", "content": "hello"}], advanced, None, Mock(), observed.append)
                self.assertEqual(bodies[0]["model"], "gemini-4-hydrogen")
                self.assertEqual(observed[0]["model"], "gemini-4-hydrogen")
                self.assertEqual(observed[-1]["fallback_reason"], "timeout")
                config = client.settings
                self.assertEqual(fallback[0]["model"], config.advanced_model if advanced else config.model)
                self.assertEqual(fallback[0]["reasoning"]["effort"], config.advanced_reasoning if advanced else config.reasoning)
                self.assertEqual(fallback[0]["max_tokens"], config.advanced_tokens if advanced else config.max_tokens)

    def test_failures_are_sequential_and_reason_is_observed(self):
        for failure, reason in [(requests.Timeout(), "timeout"), (requests.ConnectionError(), "network"),
                                (Mock(status_code=402, headers={}), "402"), (Mock(status_code=429, headers={}), "429"),
                                (Mock(status_code=404, headers={}), "404"), (Mock(status_code=503, headers={}), "503"),
                                (gateway(blocks=[]), "empty_response"), (gateway(stop="max_tokens"), "incomplete")]:
            with self.subTest(reason=reason):
                client, bodies, fallback, _ = create([failure], [response({"content": "dự phòng"})])
                observed, reserve = [], Mock(return_value=True)
                answer = client.chat([], "hello", observe=observed.append, reserve=reserve)
                self.assertEqual(answer.provider, "openrouter")
                self.assertEqual((len(bodies), len(fallback)), (1, 1))
                self.assertEqual(observed[-1]["fallback_reason"], reason)
                self.assertEqual(observed[0]["status"], "error")
                self.assertEqual(fallback[0]["reasoning"], {"effort": "low"})
                self.assertEqual(fallback[0]["model"], "google/gemini-3.5-flash-lite")
                reserve.assert_called_once()

    def test_malformed_gateway_json_falls_back(self):
        malformed = Mock(status_code=200)
        malformed.json.side_effect = ValueError("contains private key")
        client, _, _, _ = create([malformed], [response({"content": "ok"})])
        self.assertEqual(client.chat([], "hello").text, "ok")

    def test_json_invalid_vision_falls_back_same_model_tier_with_all_images(self):
        visual = {"brand": "vivo", "model": "X100s", "color": "đen", "ram_gb": None, "storage_gb": None,
                  "possible_models": ["X100s"], "evidence": [], "requires_verification": False}
        client, _, fallback, _ = create([gateway("invalid JSON")], [response({"content": json.dumps(visual)})])
        observed = []
        with patch("app.modules.ai.legacy_service.download_image", side_effect=["data:image/jpeg;base64,AQ==", "data:image/jpeg;base64,Ag=="]):
            client.chat([], "album", photo_urls=["https://res.cloudinary.com/1", "https://res.cloudinary.com/2"], observe=observed.append)
        self.assertEqual(len(fallback[0]["messages"][-1]["content"]), 3)
        self.assertEqual(observed[-1]["fallback_reason"], "invalid_response")

    def test_completed_tool_not_reexecuted_after_failover(self):
        config = replace(cfg(), gwai_api_key="gwai-test-key", search_enabled=False)
        block = {"type": "tool_use", "id": "ant-1", "name": "get_product_price", "input": {"model": "Redmi K90", "ram_gb": 12, "storage_gb": 256}}
        client, bodies, fallback, _ = create([gateway(blocks=[block], stop="tool_use"), requests.Timeout()],
                                            [response({"content": "Giá thử"})], config=config)
        observed = []
        from app.modules.catalog.service import catalog_preview
        with patch("app.modules.ai.legacy_service.catalog_preview", wraps=catalog_preview) as catalog:
            answer = client.chat([], "giá", observe=observed.append)
        catalog.assert_called_once()
        self.assertEqual(len(bodies), 2)
        self.assertEqual(len(fallback), 1)
        self.assertEqual(fallback[0]["messages"][-1]["tool_call_id"], "ant-1")
        self.assertEqual(fallback[0]["messages"][-2]["tool_calls"][0]["id"], "ant-1")
        self.assertIsNone(answer.cost)  # Credits and USD cannot be added.
        self.assertEqual({m["cost_unit"] for m in observed}, {"GWAI_CREDIT", "GWAI_UNKNOWN", "USD"})

    def test_invalid_tool_arguments_fallback_before_execution(self):
        config = replace(cfg(), gwai_api_key="gwai-test-key", search_enabled=False)
        block = {"type": "tool_use", "id": "ant-1", "name": "get_product_price", "input": {"model": "Redmi K90", "ram_gb": True, "storage_gb": 256}}
        client, _, _, _ = create([gateway(blocks=[block], stop="tool_use")], [response({"content": "Hỏi lại"})], config=config)
        observed = []
        with patch("app.modules.ai.legacy_service.catalog_preview") as catalog:
            client.chat([], "giá", observe=observed.append)
        catalog.assert_not_called()
        self.assertEqual(observed[-1]["fallback_reason"], "invalid_tool_arguments")

    def test_web_search_attempts_gwai_before_fallback(self):
        client, bodies, fallback, _ = create([gateway(blocks=[{"type": "tool_use", "id": "search-1",
            "name": "web_search", "input": {"query": "public research"}}], stop="tool_use")], [response({"content": "ok"})])
        tools = [{"type": "openrouter:web_search", "parameters": {"engine": "exa"}}]
        observed = []
        client.complete([{"role": "user", "content": "public research"}], True, tools, Mock(), observed.append)
        self.assertEqual(bodies[0]["tools"], [{"type": "web_search_20250305", "name": "web_search", "max_uses": 1}])
        self.assertEqual(observed[-1]["fallback_reason"], "web_search_not_executed")
        self.assertEqual([m["provider"] for m in observed], ["gwai", "openrouter"])
        self.assertEqual(fallback[0]["model"], "google/gemini-3.8-flash")
        self.assertEqual(fallback[0]["reasoning"], {"effort": "high"})

    def test_research_uses_hydrogen_for_tools_and_synthesis_with_openrouter_search(self):
        config = replace(cfg(), gwai_api_key="gwai-test-key", search_enabled=True, catalog_mode="disabled")
        block = {"type": "tool_use", "id": "research-1", "name": "research_product",
                 "input": {"query": "Redmi K90 specifications"}}
        search = {"content": '{"summary":"Public specifications","needs_verification":false}',
                  "annotations": [{"url_citation": {"url": "https://www.mi.com/specs"}}]}
        client, bodies, fallback, _ = create([gateway(blocks=[block], stop="tool_use"), gateway("No search"),
            gateway("No search"), gateway("Tổng hợp")],
            [response({"content": "invalid JSON"}), response(search, usage={"prompt_tokens": 10, "completion_tokens": 5,
                "cost": .01, "server_tool_use_details": {"web_search_requests": 1}})], config=config)
        answer = client.chat([], "tra cứu điện thoại")
        self.assertEqual(answer.provider, "gwai")
        self.assertIn("https://www.mi.com/specs", answer.text)
        self.assertEqual([body["model"] for body in bodies], ["gemini-4-hydrogen"] * 4)
        self.assertEqual([body["model"] for body in fallback], [config.model, config.advanced_model])
        self.assertEqual([body["reasoning"]["effort"] for body in fallback], ["low", "high"])
        self.assertEqual(json.loads(bodies[-1]["messages"][-1]["content"][0]["content"])["summary"], "Public specifications")

    def test_missing_key_graceful_fallback(self):
        client, bodies, _, _ = create([], [response({"content": "ok"})], config=replace(cfg(), gwai_api_key=""))
        observed = []
        client.chat([], "hi", observe=observed.append)
        self.assertEqual(bodies, [])
        self.assertEqual(observed[-1]["fallback_reason"], "not_configured")

    def test_fallback_failure_propagates_without_replaying_primary(self):
        client, bodies, fallback, _ = create([requests.Timeout()], [Mock(status_code=402, headers={})])
        with self.assertRaisesRegex(AIError, "402"):
            client.chat([], "hello")
        self.assertEqual((len(bodies), len(fallback)), (1, 1))

    def test_fallback_obeys_daily_quota_and_job_limit(self):
        client, bodies, fallback, _ = create([requests.Timeout()])
        with self.assertRaisesRegex(AIError, "budget"):
            client.chat([], "hello", reserve=lambda: False)
        self.assertEqual((len(bodies), len(fallback)), (1, 0))
        config = replace(cfg(), gwai_api_key="gwai-test-key", max_job_calls=1, search_enabled=False, catalog_mode="disabled")
        client, _, fallback, _ = create([requests.Timeout()], config=config)
        with self.assertRaisesRegex(AIError, "job_budget"):
            client.chat([], "hello")
        self.assertEqual(fallback, [])


class VerificationAndBreakerTests(unittest.TestCase):
    def test_real_request_waits_for_synthetic_text_probe_and_is_charged(self):
        client, bodies, _, _ = create([gateway('{"ant_ok":true}'), gateway("hi")], warm=False)
        reserve, observed = Mock(return_value=True), []
        answer = client.chat([], "private user input", reserve=reserve, observe=observed.append)
        self.assertNotIn("private user input", json.dumps(bodies[0]))
        self.assertIn("private user input", json.dumps(bodies[1]))
        self.assertEqual([m["purpose"] for m in observed], ["capability_probe", "completion"])
        self.assertEqual(answer.cost, 4)
        reserve.assert_called_once()

    def test_failed_probe_never_sends_private_data_to_gateway(self):
        client, bodies, _, _ = create([Mock(status_code=404, headers={})], [response({"content": "ok"})], warm=False)
        client.chat([], "private content")
        self.assertNotIn("private content", json.dumps(bodies))

    def test_multi_image_probe_uses_two_images_and_checks_answer(self):
        client, bodies, _, _ = create([gateway('{"colors":["red","blue"]}')], warm=False)
        client._verify("vision", Mock(), None)
        blocks = bodies[0]["messages"][0]["content"]
        self.assertEqual(sum(b["type"] == "image" for b in blocks), 2)
        self.assertNotIn('red', blocks[0]["text"])
        client, _, _, _ = create([gateway('{"colors":["blue","red"]}')], warm=False)
        with self.assertRaisesRegex(AIError, "invalid_response"):
            client._verify("vision", Mock(), None)

    def test_tools_probe_verifies_roundtrip(self):
        block = {"type": "tool_use", "id": "probe-id", "name": "ant_probe", "input": {"nonce": "ant-check"}}
        client, bodies, _, _ = create([gateway(blocks=[block], stop="tool_use"), gateway('{"ant_ok":true}')], warm=False)
        client._verify("tools", Mock(), None)
        self.assertEqual(bodies[1]["messages"][-1]["content"][0]["tool_use_id"], "probe-id")
        self.assertEqual(client.verified[(client.settings.gwai_model, "tools")][1], "supported")

    def test_cold_vision_followup_reuses_hydrogen_probe_and_all_images(self):
        first = {"brand": "vivo", "model": None, "color": "đen", "ram_gb": None, "storage_gb": None,
                 "possible_models": ["X100", "X100s"], "evidence": [], "requires_verification": True}
        final = {**first, "model": "X100s", "possible_models": ["X100s"], "requires_verification": False}
        client, bodies, fallback, _ = create([gateway('{"colors":["red","blue"]}'), gateway(json.dumps(first)),
                                             gateway(json.dumps(final))], warm=False)
        reserve = Mock(return_value=True)
        with patch("app.modules.ai.legacy_service.download_image", return_value="data:image/jpeg;base64,AQ=="):
            answer = client.chat([], "vision", photo_urls=["https://res.cloudinary.com/1", "https://res.cloudinary.com/2"], reserve=reserve)
        self.assertIn("X100s", answer.text)
        self.assertEqual(len(bodies), 3)
        self.assertEqual(fallback, [])
        self.assertEqual([body["model"] for body in bodies], ["gemini-4-hydrogen"] * 3)
        for body in bodies[1:]:
            self.assertEqual(sum(block["type"] == "image" for block in body["messages"][-1]["content"]), 2)
        self.assertEqual(reserve.call_count, 2)

    def test_probe_cache_is_shared_across_task_levels(self):
        client, bodies, fallback, _ = create([gateway('{"ant_ok":true}'), gateway(), gateway()], warm=False)
        observed = []
        for advanced in (False, True):
            client.complete([{"role": "user", "content": "hello"}], advanced, None, Mock(), observed.append)
        self.assertEqual([meta["purpose"] for meta in observed], ["capability_probe", "completion", "completion"])
        self.assertEqual([body["model"] for body in bodies], ["gemini-4-hydrogen"] * 3)
        self.assertEqual(fallback, [])

    def test_breaker_opens_and_recovers_after_five_minutes(self):
        client, bodies, fallback, now = create([requests.Timeout(), requests.Timeout(), requests.Timeout(), gateway("restored")],
                                              [response({"content": "fallback"}) for _ in range(4)])
        for _ in range(3):
            client.chat([], "hello")
        self.assertEqual(client.breaker.status()["state"], "open")
        self.assertEqual(client.breaker.status()["retry_after_seconds"], 300)
        client.chat([], "hello")
        self.assertEqual(len(bodies), 3)
        now[0] += 300
        # Capability expiry also requires a new synthetic probe after cooldown.
        for key in client.verified:
            client.verified[key] = (now[0], "supported")
        self.assertEqual(client.chat([], "hello").text, "restored")
        self.assertEqual(client.breaker.status()["state"], "closed")
        self.assertEqual(len(fallback), 4)

    def test_only_one_half_open_probe(self):
        now = [0]
        circuit = CircuitBreaker(1, lambda: now[0])
        circuit.failure()
        self.assertFalse(circuit.acquire())
        now[0] = 299
        self.assertFalse(circuit.acquire())
        now[0] = 300
        self.assertTrue(circuit.acquire())
        self.assertFalse(circuit.acquire())
        circuit.failure()
        self.assertFalse(circuit.acquire())
        now[0] = 600
        self.assertTrue(circuit.acquire())
        circuit.success()
        self.assertTrue(circuit.acquire())

    def test_success_resets_consecutive_failures(self):
        client, _, _, _ = create([requests.Timeout(), gateway(), requests.Timeout()], [response({"content": "ok"}), response({"content": "ok"})])
        for _ in range(3):
            client.chat([], "hi")
        self.assertEqual(client.breaker.status()["consecutive_failures"], 1)

    def test_repeated_model_probe_failure_trips_breaker(self):
        client, bodies, _, _ = create([Mock(status_code=404, headers={}) for _ in range(3)],
                                     [response({"content": "ok"}) for _ in range(4)], warm=False)
        for _ in range(4):
            client.chat([], "hello")
        self.assertEqual(len(bodies), 3)
        self.assertEqual(client.breaker.status()["state"], "open")

    def test_ready_reports_both_providers_without_network_or_secrets(self):
        client, _, _, _ = create()
        store, worker = Mock(), Mock()
        worker.client = client
        worker.last_heartbeat = __import__("time").monotonic()
        with (patch.dict(os.environ, TEST_ENV, clear=True), patch.object(app_lifespan, "Store", return_value=store),
              patch.object(app_lifespan, "Worker", return_value=worker), TestClient(main.app) as browser):
            result = browser.get("/ready")
        self.assertEqual(result.status_code, 200)
        providers = result.json()["providers"]
        self.assertEqual(providers["primary"]["provider"], "gwai")
        self.assertEqual(result.json()["model"], "gemini-4-hydrogen")
        self.assertNotIn("advanced_model", result.json())
        self.assertNotIn("advanced_model", providers["primary"])
        self.assertEqual(list(providers["primary"]["capabilities"]), ["gemini-4-hydrogen"])
        self.assertEqual(providers["fallback"]["provider"], "openrouter")
        self.assertEqual(providers["fallback"]["advanced_model"], client.settings.advanced_model)
        self.assertNotIn("gwai-test-key", result.text)
        client.gwai.session.post.assert_not_called()
        client.openrouter.session.post.assert_not_called()

    def test_settings_keep_legacy_env_but_default_to_gwai_and_block_write(self):
        from app.core.config import Settings
        with patch.dict(os.environ, {**TEST_ENV, "ANT_AI_PROVIDER": "openrouter", "GWAI_API_KEY": "hidden-key"}, clear=True):
            config = Settings.load()
            self.assertEqual(config.gwai_model, "gemini-4-hydrogen")
            self.assertNotIn("hidden-key", repr(config))
        with patch.dict(os.environ, {**TEST_ENV, "ANT_WEBSITE_WRITE_ENABLED": "true"}, clear=True):
            with self.assertRaises(ValueError):
                Settings.load()

    def test_gateway_model_env_selects_one_model_for_all_tasks(self):
        from app.core.config import Settings
        with patch.dict(os.environ, {**TEST_ENV, "GWAI_MODEL": "legacy-model", "GWAI_ADVANCED_MODEL": "legacy-advanced",
                                     "GWAI_MAX_TOKENS": "3072"}, clear=True):
            config = Settings.load()
        self.assertEqual(config.gwai_model, "legacy-model")
        self.assertFalse(hasattr(config, "gwai_advanced_model"))
        self.assertEqual(config.gwai_max_tokens, 3072)
        self.assertEqual(replace(config, gwai_model="other-model").gwai_model, "other-model")

    def test_missing_or_blank_gateway_model_uses_hydrogen(self):
        from app.core.config import Settings
        for extra in ({}, {"GWAI_MODEL": ""}, {"GWAI_MODEL": "   "}):
            with self.subTest(extra=extra), patch.dict(os.environ, {**TEST_ENV, **extra}, clear=True):
                self.assertEqual(Settings.load().gwai_model, "gemini-4-hydrogen")

    def test_gateway_token_budget_validated(self):
        from app.core.config import Settings
        for value in ("127", "8193", "invalid"):
            with self.subTest(value=value), patch.dict(os.environ, {**TEST_ENV, "GWAI_MAX_TOKENS": value}, clear=True):
                with self.assertRaises(ValueError):
                    Settings.load()

    def test_verification_cli_only_probes_hydrogen(self):
        self._assert_verification_cli_model("gemini-4-hydrogen")

    def test_verification_cli_uses_configured_model(self):
        self._assert_verification_cli_model("custom-gateway-model")

    def _assert_verification_cli_model(self, model):
        block = {"type": "tool_use", "id": "probe-id", "name": "ant_probe", "input": {"nonce": "ant-check"}}
        client, bodies, fallback, _ = create([gateway('{"ant_ok":true}'), gateway('{"colors":["red","blue"]}'),
            gateway(blocks=[block], stop="tool_use"), gateway('{"ant_ok":true}'), gateway('{"ant_ok":true}'),
            gateway_search('{"ant_ok":true}')], warm=False,
            config=replace(cfg(), gwai_api_key="gwai-test-key", gwai_model=model))
        client.gwai.session.get.return_value = Mock(status_code=200)
        client.gwai.session.get.return_value.json.return_value = {"data": [{"id": model}]}
        output = io.StringIO()
        model_env = {"GWAI_MODEL": " " + model + " "} if model != "gemini-4-hydrogen" else {}
        with (patch.dict(os.environ, {"GWAI_API_KEY": "gwai-test-key", **model_env,
                                      "GWAI_ADVANCED_MODEL": "legacy-advanced"}, clear=True),
              patch.object(verify_gwai, "load_dotenv"), patch.object(verify_gwai, "ProviderRouter", return_value=client) as factory,
              patch("sys.stdout", output)):
            self.assertEqual(verify_gwai.main(), 0)
        self.assertEqual(factory.call_args.args[0].gwai_model, model)
        report = json.loads(output.getvalue())
        self.assertEqual(list(report["models"]), [model])
        self.assertEqual(report["registry"]["requested_models_listed"], {model: True})
        for feature in ("text", "vision", "tools", "json", "structured_output", "web_search"):
            self.assertEqual(report["models"][model][feature], "supported")
        self.assertEqual([body["model"] for body in bodies], [model] * 6)
        self.assertEqual(fallback, [])
        client.gwai.session.close.assert_called_once()
        client.openrouter.session.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
