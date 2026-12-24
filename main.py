"""ANT dual-provider AI. Zalo -> persistent PostgreSQL queue -> AI -> private Zalo."""
import asyncio
from contextlib import asynccontextmanager
import json
import logging
import secrets
import time

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request

from services.settings import Settings
from services.ai_store import Store, QueueFull
from services.ai_router import ProviderRouter
from services.ai_worker import Worker
from services.zalo_service import send_zalo_message
from services.media import image_host, MediaError
from services.image_hosts import is_allowed_image_host

load_dotenv()
LOG = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app):
    try:
        cfg=Settings.load()
        store=Store(cfg)
        await asyncio.to_thread(store.init)
        worker=Worker(store,ProviderRouter(cfg),send_zalo_message)
    except Exception as exc:
        # Avoid printing database URI, OpenRouter key or other raw exception messages.
        raise RuntimeError("ANT startup failed: check runtime configuration and PostgreSQL ("+
                           type(exc).__name__+")") from None
    app.state.cfg,app.state.store,app.state.worker=cfg,store,worker
    worker.thread.start()
    try:
        yield
    finally:
        worker.stop.set()
        worker.wake.set()
        await asyncio.to_thread(worker.thread.join,5)


app=FastAPI(lifespan=lifespan)


@app.get("/")
def home():
    return {"status":"ANT is running"}


@app.get("/ready")
async def ready(request: Request):
    worker=request.app.state.worker
    try:
        await asyncio.to_thread(request.app.state.store.ping)
        if not worker.thread.is_alive() or time.monotonic()-worker.last_heartbeat>240:
            raise RuntimeError("worker unavailable")
    except Exception:
        raise HTTPException(status_code=503,detail="ANT not ready") from None
    providers=worker.client.status()
    return {"status":"ok","ai_provider":"gwai","providers":providers,"postgres":"ok","worker":"ok",
            "website_write":False, "features":{"vision":request.app.state.cfg.vision_enabled,
            "web_search":request.app.state.cfg.search_enabled,"catalog_mode":request.app.state.cfg.catalog_mode},
            "model":request.app.state.cfg.gwai_model,"advanced_model":request.app.state.cfg.gwai_advanced_model}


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
        return cid,mid,("[Ảnh người dùng gửi] "+text).strip(),url,album_id
    return (cid,mid,text) if text else None


@app.post("/webhook")
async def webhook(request: Request):
    cfg=request.app.state.cfg
    secret=request.headers.get("X-Bot-Api-Secret-Token","")
    if not secrets.compare_digest(secret.encode(),cfg.secret.encode()):
        raise HTTPException(status_code=403)
    # Bound memory even with chunked transfer.
    raw=bytearray()
    async for part in request.stream():
        raw.extend(part)
        if len(raw)>65536:
            raise HTTPException(status_code=413)
    try:
        data=json.loads(raw)
    except (ValueError,UnicodeError):
        raise HTTPException(status_code=400,detail="Invalid JSON") from None
    event=extract(cfg,data)
    if not event:
        return {"ok":True}
    try:
        if data.get("event_name") == "message.image.received":
            accepted=await asyncio.to_thread(request.app.state.store.enqueue_image,*event)
        elif event[2].casefold() != "/reset" and await asyncio.to_thread(
                request.app.state.store.attach_image_context,event[0],event[2]):
            accepted=True
        else:
            accepted=await asyncio.to_thread(request.app.state.store.enqueue,*event)
    except QueueFull:
        raise HTTPException(status_code=503,detail="ANT queue busy") from None
    except Exception as exc:
        LOG.warning("ANT queue issue: %s",type(exc).__name__)
        raise HTTPException(status_code=503,detail="ANT not ready") from None
    if accepted:
        request.app.state.worker.wake.set()
    # Acknowledge only after the transaction commits. No model call here.
    return {"ok":True}
