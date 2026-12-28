"""Redact secrets and unnecessary identifiers at the outbound AI boundary."""
import os
import json
import re

PRIVATE_FIELD = re.compile(r"api[_-]?key|password|passwd|secret|token|imei|serial|email|phone|address|admin_id|chat_id|sender_id", re.I)


def redact(value, cfg):
    secrets = {v for k, v in os.environ.items()
               if PRIVATE_FIELD.search(k) and len(v) >= 4}
    secrets.update(v for v in (cfg.api_key, cfg.gwai_api_key, cfg.tavily_api_key, cfg.secret, cfg.database, cfg.admin, cfg.group)
                   if isinstance(v, str) and len(v) >= 4)

    def clean(item):
        if isinstance(item, str):
            if item.lstrip().startswith(("{", "[")):
                try:
                    parsed = json.loads(item)
                except (ValueError, RecursionError):
                    pass
                else:
                    if isinstance(parsed, (dict, list)):
                        return json.dumps(clean(parsed), ensure_ascii=False)
            for secret in sorted(secrets, key=len, reverse=True):
                item = item.replace(secret, "[REDACTED]")
            item = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [REDACTED]", item)
            item = re.sub(r"(?i)\b(?:sk[-_]|gwai[-_])[A-Za-z0-9_\-]{8,}", "[REDACTED]", item)
            item = re.sub(r"(?i)\b(api[_ -]?key|password|passwd|mật khẩu|secret|token|imei|serial)(?:\s*[:=]\s*|\s+)[^\s,;]+",
                          r"\1=[REDACTED]", item)
            item = re.sub(r"\b[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}\b", "[REDACTED_EMAIL]", item)
            item = re.sub(r"(?<!\w)(?:\+84|84|0)(?:[ .-]?\d){8,10}(?!\w)|(?<!\d)\d{15}(?!\d)", "[REDACTED_ID]", item)
            return item
        if isinstance(item, list):
            return [clean(x) for x in item]
        if isinstance(item, dict):
            result = {}
            for k, v in item.items():
                if PRIVATE_FIELD.fullmatch(k):
                    result[k] = "[REDACTED]"
                elif k == "image_url" or (k == "source" and isinstance(v, dict) and v.get("type") == "base64"):
                    # Images were downloaded/validated locally; never alter base64 bytes.
                    result[k] = v
                elif k in ("signature", "data") and item.get("type") in ("thinking", "redacted_thinking"):
                    result[k] = v
                else:
                    result[k] = clean(v)
            return result
        return item
    return clean(value)
