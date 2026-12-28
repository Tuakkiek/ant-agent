"""Validated internal event DTOs, independent of Zalo's nested JSON shape."""
from typing import NamedTuple


class TextEvent(NamedTuple):
    chat_id: str
    message_id: str
    text: str


class ImageEvent(NamedTuple):
    chat_id: str
    message_id: str
    text: str
    photo_url: str
    album_id: str | None
