"""Normalize Zalo events, enforce sender/chat rules, and admit jobs."""
from app.core.logging import LOG
from app.integrations.media import image_host
from app.common.exceptions import MediaError
from app.integrations.image_hosts import is_allowed_image_host
from app.modules.webhook.schema import TextEvent, ImageEvent


def read_id(value):
    if type(value) is int:
        value=str(value)
    if not isinstance(value,str):
        return ""
    value=value.strip()
    return value if 0<len(value)<=200 and "\x00" not in value else ""


def extract(cfg,data):
    if not isinstance(data,dict) or data.get("event_name") not in ("message.text.received","message.image.received"):
        return None
    msg=data.get("message")
    if not isinstance(msg,dict):
        return None
    sender,chat=msg.get("from"),msg.get("chat")
    if not isinstance(sender,dict) or not isinstance(chat,dict):
        return None
    if sender.get("is_bot") or read_id(sender.get("id"))!=cfg.admin:
        return None
    cid,mid=read_id(chat.get("id")),read_id(msg.get("message_id"))
    is_image=data["event_name"]=="message.image.received"
    text=msg.get("caption","") if is_image else msg.get("text")
    if not cid or not mid or not isinstance(text,str):
        return None
    text=text.strip()
    if chat.get("chat_type")=="GROUP":
        mention="@"+cfg.bot
        if cid!=cfg.group or text[:len(mention)].casefold()!=mention.casefold():
            return None
        rest=text[len(mention):]
        if (not rest and not is_image) or (rest and not rest[0].isspace()):
            return None
        text=rest.strip()
    elif chat.get("chat_type")!="PRIVATE":
        return None
    album = msg.get("album")
    album_id = read_id(msg.get("album_id") or msg.get("media_group_id") or
                       (album.get("id") if isinstance(album,dict) else None)) or None
    if is_image:
        url=msg.get("photo_url")
        try:
            host=image_host(url)
        except MediaError:
            return None
        if not is_allowed_image_host(host, cfg.image_hosts):
            # Only host, never signed photo URL, token, message or image bytes.
            LOG.info("ANT image webhook host=%s (not allowlisted)",host)
        return ImageEvent(cid,mid,("[Ảnh người dùng gửi] "+text).strip(),url,album_id)
    return TextEvent(cid,mid,text) if text else None


def enqueue_event(store, event):
    if isinstance(event, ImageEvent):
        return store.enqueue_image(*event)
    if event.text.casefold() != "/reset" and store.attach_image_context(event.chat_id, event.text):
        return True
    return store.enqueue(*event)
