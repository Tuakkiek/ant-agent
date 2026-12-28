"""HTTP transport for the legacy OpenRouter integration."""
import requests

from app.common.exceptions import AIError
from app.core.privacy import redact
from app.integrations.ai_utils import retry_after

URL = "https://openrouter.ai/api/v1/chat/completions"


class OpenRouterTransport:
    def __init__(self, settings, session=None):
        self.settings = settings
        self.session = session or requests.Session()

    def _request(self,messages,advanced=False,tools=None,response_format=None):
        cfg=self.settings
        model=cfg.advanced_model if advanced else cfg.model
        body={"model":model,"messages":[{k:v for k,v in m.items() if not k.startswith("_gwai_")} for m in messages],
              "reasoning":{"effort":cfg.advanced_reasoning if advanced else cfg.reasoning},
              "max_tokens":cfg.advanced_tokens if advanced else cfg.max_tokens,
              "stream":False,
              "provider":{"data_collection":"deny","require_parameters":True}}
        if tools:
            body.update(tools=tools,tool_choice="auto")
        if response_format:
            body["response_format"] = response_format
        body = redact(body, cfg)
        try:
            response=self.session.post(URL,headers={
                "Authorization":"Bearer "+cfg.api_key,"Content-Type":"application/json",
                "X-Title":"ANT Agent"},json=body,timeout=(5,cfg.timeout),allow_redirects=False)
        except requests.RequestException:
            raise AIError("network",True) from None
        status=response.status_code
        if status!=200:
            raise AIError(str(status),status==429 or 500<=status<600,
                          retry_after(response.headers.get("Retry-After")))
        try:
            data=response.json()
            if not isinstance(data,dict) or data.get("error"):
                raise AIError("provider_response")
            choice=data["choices"][0]
            if not isinstance(choice["message"],dict):
                raise AIError("invalid_response")
            return data
        except (ValueError,KeyError,IndexError,TypeError,AttributeError):
            raise AIError("invalid_response") from None

    def close(self):
        self.session.close()
