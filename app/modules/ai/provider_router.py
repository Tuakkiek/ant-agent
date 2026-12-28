"""Sequential completion failover with synthetic capability verification and breaker."""
import base64
import io
import json
from threading import Lock
import time

from PIL import Image
from jsonschema import Draft202012Validator, ValidationError, SchemaError

from app.integrations.gwai import GWAI
from app.common.exceptions import AIError
from app.modules.ai.legacy_service import OpenRouter, parse_object, sources_from
from app.modules.catalog.service import validate


class CircuitBreaker:
    def __init__(self, threshold=3, clock=time.monotonic):
        self.threshold, self.clock = threshold, clock
        self.failures, self.opened_at, self.probing = 0, None, False
        self.lock = Lock()

    def acquire(self):
        with self.lock:
            if self.opened_at is None:
                return True
            if self.clock() - self.opened_at < 300 or self.probing:
                return False
            self.probing = True
            return True

    def success(self):
        with self.lock:
            self.failures, self.opened_at, self.probing = 0, None, False

    def failure(self):
        with self.lock:
            self.failures += 1
            if self.probing or self.failures >= self.threshold:
                self.opened_at = self.clock()
            self.probing = False

    def release(self):
        with self.lock:
            self.probing = False

    def status(self):
        with self.lock:
            remaining = max(0, 300 - (self.clock() - self.opened_at)) if self.opened_at is not None else 0
            return {"state": "half_open" if self.probing else "open" if remaining else "probe_due" if self.opened_at is not None else "closed",
                    "consecutive_failures": self.failures, "retry_after_seconds": round(remaining)}


class ProviderRouter(OpenRouter):
    def __init__(self, settings, gwai=None, openrouter=None, clock=time.monotonic):
        self.settings = settings
        self.gwai = gwai or GWAI(settings)
        self.openrouter = openrouter or OpenRouter(settings)
        self.clock = clock
        self.breaker = CircuitBreaker(settings.gwai_failure_threshold, clock)
        self.verified = {}
        self.last = {"gwai": "unverified" if settings.gwai_api_key else "not_configured", "openrouter": "unverified"}
        self.last_fallback_reason = None

    def _send(self, client, provider, messages, advanced, tools, book, observe, validator=None,
              response_format=None, fallback_reason=None, purpose="completion", tool_validator=None):
        book()
        model = (self.settings.gwai_model if provider == "gwai"
                 else (self.settings.advanced_model if advanced else self.settings.model))
        meta = {"provider": provider, "model": model, "request_id": None, "prompt_tokens": None,
                "completion_tokens": None, "cost": None, "cost_unit": "GWAI_UNKNOWN" if provider == "gwai" else "USD",
                "web_search_requests": 0, "fallback_reason": fallback_reason, "purpose": purpose}
        try:
            # Task escalation only selects an OpenRouter fallback tier.
            if provider == "gwai":
                data = client._request(messages, tools=tools, response_format=response_format)
            else:
                data = client._request(messages, advanced, tools, response_format)
            meta.update(self._metadata(data, model))
            meta.update(provider=provider, fallback_reason=fallback_reason)
            if provider == "openrouter":
                meta["cost_unit"] = "USD"
            if provider == "gwai" and any(t.get("type") == "openrouter:web_search" for t in (tools or [])):
                msg = data["choices"][0]["message"]
                if data.get("_web_search_error"):
                    raise AIError("web_search_failed")
                if msg.get("tool_calls") or not meta["web_search_requests"]:
                    raise AIError("web_search_not_executed")
                if not sources_from(msg):
                    raise AIError("web_search_missing_sources")
            self.validate_response(data, tools, validator)
            if tool_validator:
                tool_validator(data)
            msg = data["choices"][0]["message"]
            if response_format and not msg.get("tool_calls"):
                try:
                    obj = parse_object(msg["content"])
                    if response_format.get("type") == "json_schema":
                        Draft202012Validator(response_format["json_schema"]["schema"]).validate(obj)
                    elif response_format.get("type") != "json_object":
                        raise ValueError("unsupported output format")
                except (ValueError, ValidationError, SchemaError, KeyError, TypeError):
                    raise AIError("invalid_structured_output") from None
        except AIError as exc:
            meta.update(status="error", error_code=exc.code)
            if observe:
                observe(meta)
            raise
        meta.update(status="success", error_code=None)
        if observe:
            observe(meta)
        return data, meta

    def _verify(self, feature, book, observe):
        model = self.settings.gwai_model
        key = (model, feature)
        cached = self.verified.get(key)
        if cached and self.clock() - cached[0] < 300:
            if cached[1] != "supported":
                raise AIError("unsupported_" + feature)
            return
        messages = [{"role": "user", "content": 'Reply with exactly {"ant_ok":true}, no Markdown.'}]
        tools, fmt = None, None

        def check(text, *_):
            if parse_object(text) != {"ant_ok": True}:
                raise ValueError("probe failed")

        if feature == "vision":
            blocks = [{"type": "text", "text": 'What are the colors of the two images, in order? Reply only with JSON {"colors":["color1","color2"]}, using English color names.'}]
            for color in ("red", "blue"):
                buf = io.BytesIO()
                Image.new("RGB", (32, 32), color).save(buf, format="PNG")
                blocks.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()}})
            messages = [{"role": "user", "content": blocks}]
            def check(text, *_):
                if parse_object(text) != {"colors": ["red", "blue"]}:
                    raise ValueError("multi-image probe failed")
        elif feature == "tools":
            tools = [{"type": "function", "function": {"name": "ant_probe", "description": "Return the supplied nonce.",
                     "parameters": {"type": "object", "properties": {"nonce": {"type": "string"}}, "required": ["nonce"], "additionalProperties": False}}}]
            messages = [{"role": "user", "content": 'Call ant_probe with nonce "ant-check". After its result, reply only with the JSON object that result supplies.'}]
            check = None
        elif feature == "structured_output":
            fmt = {"type": "json_schema", "json_schema": {"name": "ant_probe", "strict": True,
                   "schema": {"type": "object", "properties": {"ant_ok": {"type": "boolean"}}, "required": ["ant_ok"], "additionalProperties": False}}}
        elif feature == "web_search":
            tools = [{"type": "openrouter:web_search"}]
            messages = [{"role": "user", "content": 'Search the web for the official Python downloads page. '
                         'Use the search tool and cite a result. Reply with JSON {"ant_ok":true}.'}]
        try:
            def probe_tool_call(data):
                calls = data["choices"][0]["message"].get("tool_calls") or []
                if len(calls) != 1 or json.loads(calls[0]["function"]["arguments"]) != {"nonce": "ant-check"}:
                    raise AIError("invalid_probe")
            def probe_tool_result(data):
                if data["choices"][0]["message"].get("tool_calls"):
                    raise AIError("invalid_probe")
            data, _ = self._send(self.gwai, "gwai", messages, False, tools, book, observe, check, fmt, purpose="capability_probe",
                                 tool_validator=probe_tool_call if feature == "tools" else None)
            if feature == "tools":
                msg = data["choices"][0]["message"]
                calls = msg.get("tool_calls") or []
                messages += [msg, {"role": "tool", "tool_call_id": calls[0]["id"], "content": '{"ant_ok":true}'}]
                self._send(self.gwai, "gwai", messages, False, tools, book, observe,
                           lambda text, *_: self._check_probe_json(text), purpose="capability_probe", tool_validator=probe_tool_result)
        except AIError as exc:
            if feature != "text" and (exc.code in ("400", "422") or exc.code.startswith("unsupported_")):
                self.verified[key] = (self.clock(), "unsupported")
            raise
        # A valid multi-image/JSON response also proves plain text and JSON support.
        # Follow-up attempts share this evidence and the same job quota.
        implied = {feature, "text"}
        if feature in ("vision", "tools", "json", "structured_output"):
            implied.add("json")
        for supported in implied:
            self.verified[(model, supported)] = (self.clock(), "supported")

    @staticmethod
    def _check_probe_json(text):
        if parse_object(text) != {"ant_ok": True}:
            raise ValueError("probe failed")

    def complete(self, messages, advanced, tools, book, observe, validator=None, response_format=None):
        # Validate tool arguments before any tool executes, allowing safe provider failover.
        def check_tools(data):
            for call in data["choices"][0]["message"].get("tool_calls") or []:
                try:
                    validate(call["function"]["name"], json.loads(call["function"]["arguments"]), self.settings)
                except (ValueError, TypeError, KeyError):
                    raise AIError("invalid_tool_arguments") from None
        reason = None
        if not self.settings.gwai_api_key:
            reason = "not_configured"
        elif not self.breaker.acquire():
            reason = "circuit_open"
        else:
            try:
                features = []
                if any(isinstance(m.get("content"), list) and any(b.get("type") == "image_url" for b in m["content"]) for m in messages):
                    features.append("vision")
                if any(t.get("type") == "function" for t in (tools or [])):
                    features.append("tools")
                if validator:
                    features.append("json")
                if response_format:
                    features.append("json" if response_format.get("type") == "json_object" else "structured_output")
                features.append("text")
                for feature in features:
                    self._verify(feature, book, observe)
                result = self._send(self.gwai, "gwai", messages, advanced, tools, book, observe, validator, response_format,
                                    tool_validator=check_tools)
            except AIError as exc:
                if exc.code in ("budget", "job_budget"):
                    self.breaker.release()
                    raise
                reason = exc.code
                self.last["gwai"] = exc.code
                if exc.code.startswith(("unsupported_", "web_search_")):
                    self.breaker.release()
                else:
                    self.breaker.failure()
            except Exception:
                self.breaker.release()
                raise
            else:
                self.last["gwai"] = "success"
                self.last_fallback_reason = None
                if any(t.get("type") == "openrouter:web_search" for t in (tools or [])):
                    self.verified[(self.settings.gwai_model, "web_search")] = (self.clock(), "supported")
                self.breaker.success()
                return result
        self.last_fallback_reason = reason
        try:
            result = self._send(self.openrouter, "openrouter", messages, advanced, tools, book, observe,
                                validator, response_format, reason, tool_validator=check_tools)
        except AIError as exc:
            self.last["openrouter"] = exc.code
            raise
        self.last["openrouter"] = "success"
        return result

    def status(self):
        cfg = self.settings
        verified = self.verified.copy()
        return {"primary": {"provider": "gwai", "configured": bool(cfg.gwai_api_key), "last_status": self.last["gwai"],
                            "model": cfg.gwai_model, "circuit": self.breaker.status(),
                            "capabilities": {cfg.gwai_model: {feature: {"status": status if self.clock()-at < 300 else "expired"}
                                                      for (m, feature), (at, status) in verified.items() if m == cfg.gwai_model}},
                            "web_search": "gwai_first"},
                "fallback": {"provider": "openrouter", "configured": bool(cfg.api_key), "last_status": self.last["openrouter"],
                             "last_fallback_reason": self.last_fallback_reason,
                             "model": cfg.model, "advanced_model": cfg.advanced_model}}

    def close(self):
        self.gwai.close()
        self.openrouter.close()
