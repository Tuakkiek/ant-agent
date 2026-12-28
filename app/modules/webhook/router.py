"""HTTP controller for Zalo events; AI processing happens in the worker."""
import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.dependencies import get_settings, get_store, get_worker
from app.common.constants import MAX_WEBHOOK_BYTES
from app.common.exceptions import QueueFull
from app.core.config import Settings
from app.core.logging import LOG
from app.core.security import verify_webhook_secret
from app.modules.ai.worker import Worker
from app.modules.jobs.repository import Store
from app.modules.webhook.service import enqueue_event, extract


router = APIRouter(tags=["webhook"])


@router.post("/webhook", dependencies=[Depends(verify_webhook_secret)])
async def webhook(
    request: Request,
    cfg: Settings = Depends(get_settings),
    store: Store = Depends(get_store),
    worker: Worker = Depends(get_worker),
):
    raw = bytearray()
    async for part in request.stream():
        raw.extend(part)
        if len(raw) > MAX_WEBHOOK_BYTES:
            raise HTTPException(status_code=413)
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(status_code=400, detail="Invalid JSON") from None
    event = extract(cfg, data)
    if not event:
        return {"ok": True}
    try:
        accepted = await asyncio.to_thread(enqueue_event, store, event)
    except QueueFull:
        raise HTTPException(status_code=503, detail="ANT queue busy") from None
    except Exception as exc:
        LOG.warning("ANT queue issue: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="ANT not ready") from None
    if accepted:
        worker.wake.set()
    # Confirm only after PostgreSQL commits; no AI call in the request handler.
    return {"ok": True}
