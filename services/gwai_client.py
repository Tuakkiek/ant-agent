"""Anthropic Messages transport. No OpenAI-only parameters reach GWAI."""
import json
import math
import re

import requests

from .ai_privacy import redact
from .openrouter_client import AIError, retry_after, usage_int


class GWAI:
    def __init__(self, settings, session=None):
        self.settings = settings
        self.session = session or requests.Session()

    @staticmethod
    def messages(messages):
        system, result = [], []
        for msg in messages:
            role, content = msg["role"], msg.get("content")
            if role == "system":
                system.append(content)
                continue
            if role == "assistant" and isinstance(msg.get("_gwai_content"), list):
                result.append({"role": role, "content": msg["_gwai_content"]})
                continue
            blocks = []
            if role == "tool":
                role = "user"
                blocks.append({"type": "tool_result", "tool_use_id": msg["tool_call_id"], "content": content})
            elif isinstance(content, str) and content:
                blocks.append({"type": "text", "text": content})
            elif isinstance(content, list):
                for block in content:
                    if block.get("type") == "text":
                        blocks.append({"type": "text", "text": block["text"]})
                    elif block.get("type") == "image_url":
                        match = re.fullmatch(r"data:(image/(?:jpeg|png|gif|webp));base64,([A-Za-z0-9+/=\r\n]+)", block["image_url"]["url"])
                        if not match:
                            raise AIError("unsupported_image")
                        blocks.append({"type": "image", "source": {"type": "base64", "media_type": match[1], "data": match[2]}})
                    else:
                        raise AIError("unsupported_content")
            for call in msg.get("tool_calls") or []:
                blocks.append({"type": "tool_use", "id": call["id"], "name": call["function"]["name"],
                               "input": json.loads(call["function"]["arguments"])})
            if not blocks or role not in ("user", "assistant"):
                raise AIError("unsupported_content")
            if result and result[-1]["role"] == role:
                result[-1]["content"].extend(blocks)
            else:
                result.append({"role": role, "content": blocks})
        return "\n\n".join(system), result

    def _request(self, messages, advanced=False, tools=None, response_format=None):
        cfg = self.settings
        if not cfg.gwai_api_key:
            raise AIError("not_configured")
        if any(t.get("type") != "function" for t in (tools or [])):
            # Native server search semantics/citations have not been verified on this gateway.
            raise AIError("unsupported_web_search")
        system, converted = self.messages(redact(messages, cfg))
        body = {"model": cfg.gwai_advanced_model if advanced else cfg.gwai_model,
                "system": system, "messages": converted, "stream": False,
                "max_tokens": cfg.advanced_tokens if advanced else cfg.max_tokens}
        if tools:
            body["tools"] = [{"name": t["function"]["name"], "description": t["function"].get("description", ""),
                              "input_schema": t["function"]["parameters"]} for t in tools]
            body["tool_choice"] = {"type": "auto"}
        if response_format:
            if response_format.get("type") != "json_schema":
                raise AIError("unsupported_structured_output")
            body["output_config"] = {"format": {"type": "json_schema", "schema": response_format["json_schema"]["schema"]}}
        try:
            response = self.session.post(cfg.gwai_base_url + "/v1/messages", headers={
                "x-api-key": cfg.gwai_api_key, "anthropic-version": "2023-06-01",
                "content-type": "application/json"}, json=body, timeout=(5, cfg.gwai_timeout), allow_redirects=False)
        except requests.Timeout:
            raise AIError("timeout", True) from None
        except requests.RequestException:
            raise AIError("network", True) from None
        if response.status_code != 200:
            raise AIError(str(response.status_code), response.status_code == 429 or 500 <= response.status_code < 600,
                          retry_after(response.headers.get("Retry-After")))
        try:
            return self.normalize(response.json())
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            raise AIError("invalid_response") from None

    @staticmethod
    def normalize(data):
        if not isinstance(data, dict) or data.get("error") or data.get("type") != "message":
            raise AIError("invalid_response")
        if not isinstance(data.get("content"), list):
            raise AIError("invalid_response")
        text, calls = [], []
        for block in data["content"]:
            if block["type"] == "text":
                if not isinstance(block["text"], str):
                    raise AIError("invalid_response")
                text.append(block["text"])
            elif block["type"] == "tool_use":
                if not isinstance(block["input"], dict):
                    raise AIError("invalid_tool_calls")
                calls.append({"type": "function", "id": block["id"], "function": {
                    "name": block["name"], "arguments": json.dumps(block["input"], ensure_ascii=False)}})
            elif block["type"] not in ("thinking", "redacted_thinking"):
                raise AIError("unsupported_response")
        usage = data.get("usage") or {}
        if not isinstance(usage, dict):
            raise AIError("invalid_response")
        cost = usage.get("credits")
        unit = "GWAI_CREDIT"
        if cost is None:
            cost, unit = usage.get("cost"), "GWAI_UNKNOWN"
        if type(cost) not in (float, int) or not math.isfinite(cost) or cost < 0:
            cost = None
        # Cached tokens are additional Anthropic input buckets; unknown buckets stay unknown.
        tokens = [usage_int(usage.get("input_tokens")),
                  usage_int(usage.get("cache_read_input_tokens", 0)), usage_int(usage.get("cache_creation_input_tokens", 0))]
        prompt = sum(tokens) if all(t is not None for t in tokens) else None
        if prompt is not None and prompt > 2**31 - 1:
            prompt = None
        return {"id": data.get("id"), "model": data.get("model"), "_provider": "gwai", "_cost_unit": unit,
                "choices": [{"finish_reason": {"end_turn": "stop", "tool_use": "tool_calls", "max_tokens": "length"}.get(data.get("stop_reason"), "invalid"),
                             "message": {"role": "assistant", "content": "\n".join(text) or None,
                                         "tool_calls": calls, "_gwai_content": data["content"]}}],
                "usage": {"prompt_tokens": prompt, "completion_tokens": usage_int(usage.get("output_tokens")), "cost": cost}}

    def close(self):
        self.session.close()
