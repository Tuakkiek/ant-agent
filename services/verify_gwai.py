"""Run synthetic gateway probes without PostgreSQL, Zalo, or private user data.

python -m services.verify_gwai
"""
from dataclasses import replace
from datetime import datetime, timezone
import json
import os

from dotenv import load_dotenv
import requests

from .ai_router import ProviderRouter
from .openrouter_client import AIError
from .settings import Settings


def main():
    load_dotenv()
    cfg = Settings("probe-admin", "probe-group", "ANT", "", "", "", "", 30, 512, 12000, 10, 1, 100, 7, 30,
                   gwai_api_key=os.getenv("GWAI_API_KEY", "").strip())
    cfg = replace(cfg, gwai_model=os.getenv("GWAI_MODEL", cfg.gwai_model),
                  gwai_advanced_model=os.getenv("GWAI_ADVANCED_MODEL", cfg.gwai_advanced_model))
    router = ProviderRouter(cfg)
    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "base_url": cfg.gwai_base_url,
              "configured": bool(cfg.gwai_api_key), "registry": {}, "models": {}, "usage": []}
    try:
        try:
            response = router.gwai.session.get(cfg.gwai_base_url + "/v1/models",
                headers={"x-api-key": cfg.gwai_api_key, "anthropic-version": "2023-06-01"},
                timeout=(5, 20), allow_redirects=False)
            report["registry"]["http_status"] = response.status_code
            if response.status_code == 200:
                ids = [m["id"] for m in response.json().get("data", []) if isinstance(m, dict) and isinstance(m.get("id"), str)]
                report["registry"]["requested_models_listed"] = {m: m in ids for m in (cfg.gwai_model, cfg.gwai_advanced_model)}
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
            report["registry"]["error"] = "registry_unavailable"
        def book():
            pass
        for advanced, model in ((False, cfg.gwai_model), (True, cfg.gwai_advanced_model)):
            features = report["models"][model] = {"web_search": "unverified_fallback"}
            for feature in ("text", "vision", "tools", "json", "structured_output"):
                if not cfg.gwai_api_key:
                    features[feature] = "not_configured"
                    continue
                try:
                    router._verify(feature, advanced, book, report["usage"].append)
                    features[feature] = "supported"
                except AIError as exc:
                    features[feature] = exc.code
                    if feature == "text":
                        break
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if all(m.get("text") == "supported" for m in report["models"].values()) else 2
    finally:
        router.close()


if __name__ == "__main__":
    raise SystemExit(main())
