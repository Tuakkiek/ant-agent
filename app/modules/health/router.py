"""Liveness and readiness HTTP endpoints."""
import asyncio
import time

from fastapi import APIRouter, Depends, HTTPException

from app.api.dependencies import get_settings, get_store, get_worker
from app.core.config import Settings
from app.modules.ai.worker import Worker
from app.modules.jobs.repository import Store


router = APIRouter(tags=["health"])


@router.get("/")
def home():
    return {"status": "ANT is running"}


@router.get("/ready")
async def ready(
    cfg: Settings = Depends(get_settings),
    store: Store = Depends(get_store),
    worker: Worker = Depends(get_worker),
):
    try:
        await asyncio.to_thread(store.ping)
        if not worker.thread.is_alive() or time.monotonic() - worker.last_heartbeat > 240:
            raise RuntimeError("worker unavailable")
    except Exception:
        raise HTTPException(status_code=503, detail="ANT not ready") from None
    return {
        "status": "ok", "ai_provider": "gwai", "providers": worker.client.status(),
        "postgres": "ok", "worker": "ok", "website_write": False,
        "features": {"vision": cfg.vision_enabled, "web_search": cfg.search_enabled,
                     "catalog_mode": cfg.catalog_mode},
        "model": cfg.gwai_model,
    }
