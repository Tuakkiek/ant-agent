"""ANT application entry point: assemble routes and application lifecycle."""
from fastapi import FastAPI

from app.api.v1.router import router
from app.core.lifespan import lifespan


app = FastAPI(title="ANT Backend", lifespan=lifespan)
app.include_router(router)
