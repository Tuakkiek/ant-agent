"""Use Uvicorn's configured logger without changing global logging handlers."""
import logging


LOG = logging.getLogger("uvicorn.error")
