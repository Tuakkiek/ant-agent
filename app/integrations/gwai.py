"""Anthropic Messages transport. No OpenAI-only parameters reach GWAI."""
import json
import math
import re

import requests

from app.core.privacy import redact
from app.common.exceptions import AIError
from app.integrations.ai_utils import retry_after, usage_int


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

    def _request(self, messages, tools=None, response_format=None):
        cfg = self.settings
        if not cfg.gwai_api_key:
            raise AIError("not_configured")
        system, converted = self.messages(redact(messages, cfg))
        body = {"model": cfg.gwai_model,
                "system": system, "messages": converted, "stream": False,
                "max_tokens": cfg.gwai_max_tokens}
        if tools:
            body["tools"] = []
            for t in tools:
                if t.get("type") == "openrouter:web_search":
                    body["tools"].append({"type": cfg.gwai_web_search_tool, "name": "web_search",
                                          "max_uses": cfg.gwai_web_search_max_uses})
                elif t.get("type") == "function":
                    body["tools"].append({"name": t["function"]["name"],
                                          "description": t["function"].get("description", ""),
                                          "input_schema": t["function"]["parameters"]})
                else:
                    raise AIError("unsupported_tool")
            body["tool_choice"] = {"type": "auto"}
        if response_format:
            if response_format.get("type") == "json_object":
                body["system"] += '\nReturn one valid JSON object only, without Markdown.'
            elif response_format.get("type") == "json_schema":
                body["output_config"] = {"format": {"type": "json_schema", "schema": response_format["json_schema"]["schema"]}}
            else:
                raise AIError("unsupported_structured_output")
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
        text, calls, annotations = [], [], []
        search_ids, search_results = set(), set()
        search_error = False
        for block in data["content"]:
            if block["type"] == "text":
                if not isinstance(block["text"], str):
                    raise AIError("invalid_response")
                text.append(block["text"])
                for citation in block.get("citations") or []:
                    if isinstance(citation, dict) and citation.get("type") == "web_search_result_location":
                        annotations.append({"url_citation": {"url": citation.get("url")}})
            elif block["type"] == "tool_use":
                if not isinstance(block["input"], dict):
                    raise AIError("invalid_tool_calls")
                calls.append({"type": "function", "id": block["id"], "function": {
                    "name": block["name"], "arguments": json.dumps(block["input"], ensure_ascii=False)}})
            elif block["type"] == "server_tool_use" and block.get("name") == "web_search":
                if isinstance(block.get("id"), str):
                    search_ids.add(block["id"])
            elif block["type"] == "web_search_tool_result":
                results = block.get("content")
                if isinstance(results, dict) and results.get("type") == "web_search_tool_result_error":
                    search_error = True
                elif isinstance(results, list):
                    if isinstance(block.get("tool_use_id"), str):
                        search_results.add(block["tool_use_id"])
                    for result in results:
                        if isinstance(result, dict) and result.get("type") == "web_search_result":
                            annotations.append({"url_citation": {"url": result.get("url")}})
                else:
                    raise AIError("invalid_response")
            elif block["type"] not in ("thinking", "redacted_thinking"):
                raise AIError("unsupported_response")
        usage = data.get("usage") or {}
        if not isinstance(usage, dict):
            raise AIError("invalid_response")
        server_usage = usage.get("server_tool_use") or {}
        searches = usage_int(server_usage.get("web_search_requests")) if isinstance(server_usage, dict) else None
        searches = searches if searches is not None else len(search_ids & search_results)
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
                "_web_search_error": search_error,
                "choices": [{"finish_reason": {"end_turn": "stop", "tool_use": "tool_calls", "max_tokens": "length"}.get(data.get("stop_reason"), "invalid"),
                             "message": {"role": "assistant", "content": "\n".join(text) or None,
                                         "tool_calls": calls, "annotations": annotations, "_gwai_content": data["content"]}}],
                "usage": {"prompt_tokens": prompt, "completion_tokens": usage_int(usage.get("output_tokens")), "cost": cost,
                          "server_tool_use_details": {"web_search_requests": searches}}}

    def close(self):
        self.session.close()
