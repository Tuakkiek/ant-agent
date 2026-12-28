"""Assemble the current API; retain existing public URLs for Zalo."""
from fastapi import APIRouter

from app.modules.health.router import router as health_router
from app.modules.webhook.router import router as webhook_router


router = APIRouter()
router.include_router(health_router)
router.include_router(webhook_router)
