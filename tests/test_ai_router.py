import copy
from dataclasses import replace
import json
import os
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import requests

import main
from services.ai_router import ProviderRouter, CircuitBreaker
from services.gwai_client import GWAI
from services.openrouter_client import OpenRouter, AIError, parse_object
from test_engine import cfg, response, tool
from test_media import TEST_ENV


def gateway(text="GWAI OK", blocks=None, stop="end_turn", usage=None):
    r = Mock(status_code=200)
    r.json.return_value = {"id": "msg-test", "type": "message", "model": "gemini-4-hydrogen",
                           "content": blocks if blocks is not None else [{"type": "text", "text": text}],
                           "stop_reason": stop, "usage": usage or {"input_tokens": 8, "output_tokens": 3, "credits": 2}}
    return r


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
        for model in (config.gwai_model, config.gwai_advanced_model):
            for feature in ("text", "vision", "tools", "json", "structured_output"):
                client.verified[(model, feature)] = (now[0], "supported")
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

    def test_advanced_model(self):
        client, bodies, _, _ = create([gateway()])
        client.complete([{"role": "user", "content": "hello"}], True, None, Mock(), None)
        self.assertEqual(bodies[0]["model"], "gemini-4-carbon")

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
        with patch("services.openrouter_client.download_image", side_effect=["data:image/jpeg;base64,AQ==", "data:image/jpeg;base64,Ag=="]):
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

    def test_json_object_mode_uses_verified_fallback_protocol(self):
        client, bodies, fallback, _ = create([], [response({"content": '{"ok":true}'})])
        observed = []
        client.complete([{"role": "user", "content": "JSON"}], False, None, Mock(), observed.append,
                        response_format={"type": "json_object"})
        self.assertEqual(bodies, [])
        self.assertEqual(fallback[0]["response_format"], {"type": "json_object"})
        self.assertEqual(observed[-1]["fallback_reason"], "unsupported_json_mode")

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
        with patch("services.openrouter_client.download_image", side_effect=["data:image/jpeg;base64,AQ==", "data:image/jpeg;base64,Ag=="]):
            client.chat([], "album", photo_urls=["https://res.cloudinary.com/1", "https://res.cloudinary.com/2"], observe=observed.append)
        self.assertEqual(len(fallback[0]["messages"][-1]["content"]), 3)
        self.assertEqual(observed[-1]["fallback_reason"], "invalid_response")

    def test_completed_tool_not_reexecuted_after_failover(self):
        config = replace(cfg(), gwai_api_key="gwai-test-key", search_enabled=False)
        block = {"type": "tool_use", "id": "ant-1", "name": "get_product_price", "input": {"model": "Redmi K90", "ram_gb": 12, "storage_gb": 256}}
        client, bodies, fallback, _ = create([gateway(blocks=[block], stop="tool_use"), requests.Timeout()],
                                            [response({"content": "Giá thử"})], config=config)
        observed = []
        from services.ai_tools import catalog_preview
        with patch("services.openrouter_client.catalog_preview", wraps=catalog_preview) as catalog:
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
        with patch("services.openrouter_client.catalog_preview") as catalog:
            client.chat([], "giá", observe=observed.append)
        catalog.assert_not_called()
        self.assertEqual(observed[-1]["fallback_reason"], "invalid_tool_arguments")

    def test_unsupported_web_search_uses_only_fallback_for_search(self):
        client, bodies, fallback, _ = create([], [response({"content": "ok"})])
        tools = [{"type": "openrouter:web_search", "parameters": {"engine": "exa"}}]
        observed = []
        client.complete([{"role": "user", "content": "public research"}], True, tools, Mock(), observed.append)
        self.assertEqual(bodies, [])
        self.assertEqual(observed[-1]["fallback_reason"], "unsupported_web_search")
        self.assertEqual(fallback[0]["model"], "google/gemini-3.8-flash")
        self.assertEqual(fallback[0]["reasoning"], {"effort": "high"})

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
        client._verify("vision", False, Mock(), None)
        blocks = bodies[0]["messages"][0]["content"]
        self.assertEqual(sum(b["type"] == "image" for b in blocks), 2)
        self.assertNotIn('red', blocks[0]["text"])
        client, _, _, _ = create([gateway('{"colors":["blue","red"]}')], warm=False)
        with self.assertRaisesRegex(AIError, "invalid_response"):
            client._verify("vision", False, Mock(), None)

    def test_tools_probe_verifies_roundtrip(self):
        block = {"type": "tool_use", "id": "probe-id", "name": "ant_probe", "input": {"nonce": "ant-check"}}
        client, bodies, _, _ = create([gateway(blocks=[block], stop="tool_use"), gateway('{"ant_ok":true}')], warm=False)
        client._verify("tools", False, Mock(), None)
        self.assertEqual(bodies[1]["messages"][-1]["content"][0]["tool_use_id"], "probe-id")
        self.assertEqual(client.verified[(client.settings.gwai_model, "tools")][1], "supported")

    def test_cold_vision_escalation_stays_within_existing_six_call_limit(self):
        first = {"brand": "vivo", "model": None, "color": "đen", "ram_gb": None, "storage_gb": None,
                 "possible_models": ["X100", "X100s"], "evidence": [], "requires_verification": True}
        final = {**first, "model": "X100s", "possible_models": ["X100s"], "requires_verification": False}
        client, bodies, fallback, _ = create([gateway('{"colors":["red","blue"]}'), gateway(json.dumps(first)),
                                             gateway('{"colors":["red","blue"]}'), gateway(json.dumps(final))], warm=False)
        reserve = Mock(return_value=True)
        with patch("services.openrouter_client.download_image", return_value="data:image/jpeg;base64,AQ=="):
            answer = client.chat([], "vision", photo_urls=["https://res.cloudinary.com/1"], reserve=reserve)
        self.assertIn("X100s", answer.text)
        self.assertEqual(len(bodies), 4)
        self.assertEqual(fallback, [])
        self.assertEqual([body["model"] for body in bodies], ["gemini-4-hydrogen"] * 2 + ["gemini-4-carbon"] * 2)
        self.assertEqual(reserve.call_count, 3)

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
        with (patch.dict(os.environ, TEST_ENV, clear=True), patch.object(main, "Store", return_value=store),
              patch.object(main, "Worker", return_value=worker), TestClient(main.app) as browser):
            result = browser.get("/ready")
        self.assertEqual(result.status_code, 200)
        providers = result.json()["providers"]
        self.assertEqual(providers["primary"]["provider"], "gwai")
        self.assertEqual(providers["fallback"]["provider"], "openrouter")
        self.assertNotIn("gwai-test-key", result.text)
        client.gwai.session.post.assert_not_called()
        client.openrouter.session.post.assert_not_called()

    def test_settings_keep_legacy_env_but_default_to_gwai_and_block_write(self):
        from services.settings import Settings
        with patch.dict(os.environ, {**TEST_ENV, "ANT_AI_PROVIDER": "openrouter", "GWAI_API_KEY": "hidden-key"}, clear=True):
            config = Settings.load()
            self.assertEqual(config.gwai_model, "gemini-4-hydrogen")
            self.assertNotIn("hidden-key", repr(config))
        with patch.dict(os.environ, {**TEST_ENV, "ANT_WEBSITE_WRITE_ENABLED": "true"}, clear=True):
            with self.assertRaises(ValueError):
                Settings.load()


if __name__ == "__main__":
    unittest.main()
