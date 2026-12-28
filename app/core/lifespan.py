"""Create dependencies and start/stop the FIFO worker with the application."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

from app.core.config import Settings
from app.integrations.zalo import send_zalo_message
from app.modules.ai.service import GWAIChat
from app.modules.ai.worker import Worker
from app.modules.jobs.repository import Store


@asynccontextmanager
async def lifespan(app):
    # Resolve from the backend root even after moving this file into app/core.
    # Runtime environment variables retain precedence over .env.
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    try:
        cfg = Settings.load()
        store = Store(cfg)
        await asyncio.to_thread(store.init)
        worker = Worker(store, GWAIChat(cfg), send_zalo_message)
    except Exception as exc:
        raise RuntimeError(
            "ANT startup failed: check runtime configuration and PostgreSQL ("
            + type(exc).__name__ + ")"
        ) from None
    app.state.cfg, app.state.store, app.state.worker = cfg, store, worker
    worker.thread.start()
    try:
        yield
    finally:
        worker.stop.set()
        worker.wake.set()
        await asyncio.to_thread(worker.thread.join, 5)
