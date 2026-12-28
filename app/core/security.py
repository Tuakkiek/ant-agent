"""Authentication at the incoming Zalo webhook boundary."""
import secrets

from fastapi import Depends, HTTPException, Request

from app.api.dependencies import get_settings
from app.core.config import Settings


def verify_webhook_secret(request: Request, cfg: Settings = Depends(get_settings)):
    secret = request.headers.get("X-Bot-Api-Secret-Token", "")
    if not secrets.compare_digest(secret.encode(), cfg.secret.encode()):
        raise HTTPException(status_code=403)
