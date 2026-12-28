"""Access dependencies initialized once during application startup."""
from fastapi import Request

from app.core.config import Settings
from app.modules.ai.worker import Worker
from app.modules.jobs.repository import Store


def get_settings(request: Request) -> Settings:
    return request.app.state.cfg


def get_store(request: Request) -> Store:
    return request.app.state.store


def get_worker(request: Request) -> Worker:
    return request.app.state.worker
