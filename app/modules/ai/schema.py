"""Data returned by an AI conversation, independent of its provider."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Answer:
    text: str
    request_id: str | None = None
    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost: float | None = None
    provider: str | None = None
    cost_unit: str | None = None
