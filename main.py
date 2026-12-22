"""ANT Phase 5 Chat. Zalo → Gmail → Dot. Tùy chọn nhận phản hồi riêng."""

import logging
import os
import secrets
import time
from threading import Lock
from contextlib import asynccontextmanager
import asyncio

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request

from services.gmail_listener import configured_listener
from services.gmail_service import send_task_to_dot, reply_to_dot
from services.zalo_service import send_zalo_message

load_dotenv()


ADMIN_ID = os.environ["ADMIN_ID"].strip()
GROUP_ID = os.environ["GROUP_ID"].strip()
BOT_NAME = os.environ["BOT_NAME"].strip().removeprefix("@").strip()
WEBHOOK_SECRET = os.environ["ZALO_WEBHOOK_SECRET"]
if not all((ADMIN_ID, GROUP_ID, BOT_NAME, WEBHOOK_SECRET.strip())):
    raise RuntimeError("Thiếu cấu hình xác thực Zalo của ANT.")

@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        listener = await asyncio.to_thread(configured_listener, ADMIN_ID, GROUP_ID, send_zalo_message)
    except Exception as exc:
        # Không cho chuỗi kết nối hoặc mật khẩu lọt vào traceback.
        raise RuntimeError("ANT: startup failed. Check PostgreSQL, credentials, mode and permissions. "
                           + type(exc).__name__) from None
    app.state.listener = listener
    app.state.inbox = asyncio.Lock()
    if listener:
        listener.worker.start()
    try:
        yield
    finally:
        if listener:
            listener.stop.set()
            await asyncio.to_thread(listener.worker.join, 5)


app = FastAPI(lifespan=lifespan)

# Chỉ dùng RAM ở chế độ off để chạy Phase 3 khi không có PostgreSQL.
processed_messages: dict[tuple[str, str], float] = {}
message_lock = Lock()
DEDUP_SECONDS = 24 * 60 * 60


@app.get("/")
def home():
    return {"status": "ANT is running"}


def memory_duplicate(key: tuple[str, str]) -> bool:
    with message_lock:
        now = time.monotonic()
        expired = [
            k for k, seen in processed_messages.items()
            if now - seen >= DEDUP_SECONDS
        ]
        for k in expired:
            del processed_messages[k]
        if key in processed_messages:
            return True
        processed_messages[key] = now
        return False


@app.get("/ready")
async def ready():
    listener = getattr(app.state, "listener", None)
    if listener is None:
        return {"status": "ok", "mode": "off", "postgres": "disabled"}
    try:
        await asyncio.to_thread(listener.store.ping)
        if not listener.worker.is_alive():
            raise RuntimeError("Worker stopped")
    except Exception:
        raise HTTPException(status_code=503, detail="ANT not ready") from None
    return {"status": "ok", "phase": 5, "chat": "direct", "mode": listener.mode, "postgres": "ok"}


def read_id(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if type(value) is int:
        return str(value)
    return ""


def extract_command(chat_type: str, chat_id: str, text: str) -> str:
    """Giữ nguyên nội dung, chỉ bỏ khoảng trắng ngoài cùng và tag đầu tin nhóm."""
    text = text.strip()
    if chat_type == "PRIVATE":
        return text
    if chat_type != "GROUP" or chat_id != GROUP_ID:
        return ""

    mention = f"@{BOT_NAME}"
    if text[:len(mention)].casefold() != mention.casefold():
        return ""
    rest = text[len(mention):]
    # Tránh nhận nhầm @TênBotKhác khi bot có tên @TênBot.
    if not rest or not rest[0].isspace():
        return ""
    return rest.strip()


def reply_zalo(chat_id: str, text: str) -> None:
    try:
        send_zalo_message(chat_id, text)
    except Exception as exc:
        # Không ghi URL của Zalo vì URL có thể chứa bot token.
        print(f"Zalo reply error: {type(exc).__name__}", flush=True)


def process_command(command: str, key: tuple[str, str], listener) -> None:
    chat_id = ADMIN_ID
    # Không tra COMMANDS, không đổi chữ hoa/thường, không thực thi lệnh ở backend.
    try:
        previous = (listener.store.latest(listener.mode, listener.address, listener.admin)
                    if listener else None)
        if previous:
            result = reply_to_dot(command, *previous)
            if result.get("threadId") != previous[1]:
                raise RuntimeError("Gmail chưa xác nhận chuỗi thư.")
        else:
            result = send_task_to_dot(command)
        if not isinstance(result, dict) or not result.get("id"):
            raise RuntimeError("Gmail chưa trả mã thư.")
    except Exception as exc:
        if listener:
            try:
                listener.store.uncertain(key)
            except Exception as store_error:
                logging.getLogger("uvicorn.error").error("ANT: check untracked job (%s)", type(store_error).__name__)
        print(f"Gmail error: {type(exc).__name__}", flush=True)
        # Không tự gửi lại vì Gmail có thể đã nhận thư trước khi kết nối bị ngắt.
        reply_zalo(chat_id, "ANT chưa xác nhận được việc gửi thư. Hãy kiểm tra Gmail trước khi gửi lại.")
        return

    print("Gmail accepted", flush=True)
    if listener:
        try:
            # Chỉ thử lại việc lưu ID. Không tự động gọi lại API gửi email.
            for attempt in range(3):
                try:
                    listener.store.track(key, result)
                    break
                except Exception:
                    if attempt == 2:
                        raise
                    time.sleep(1 + attempt)
        except Exception as exc:
            print(f"ANT tracking error: {type(exc).__name__}", flush=True)
            reply_zalo(chat_id, "Đã gửi thư. ANT chưa theo dõi được phản hồi, hãy kiểm tra Gmail.")
            return
    if not listener or listener.mode == "preview":
        reply_zalo(chat_id, "ANT đã gửi email tới Dot.")


async def ordered_command(command, key, listener):
    async with app.state.inbox:
        await asyncio.to_thread(process_command,command,key,listener)


@app.post("/webhook")
async def webhook(request: Request, background_tasks: BackgroundTasks):
    token = request.headers.get("X-Bot-Api-Secret-Token", "")
    if not secrets.compare_digest(token.encode(), WEBHOOK_SECRET.encode()):
        raise HTTPException(status_code=403)

    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON") from None

    if not isinstance(data, dict) or data.get("event_name") != "message.text.received":
        return {"ok": True}
    message = data.get("message")
    if not isinstance(message, dict):
        return {"ok": True}
    sender = message.get("from")
    chat = message.get("chat")
    if not isinstance(sender, dict) or not isinstance(chat, dict):
        return {"ok": True}
    if sender.get("is_bot") or read_id(sender.get("id")) != ADMIN_ID:
        return {"ok": True}

    chat_id = read_id(chat.get("id"))
    message_id = read_id(message.get("message_id"))
    text = message.get("text")
    if not chat_id or not message_id or not isinstance(text, str):
        return {"ok": True}

    command = extract_command(chat.get("chat_type"), chat_id, text)
    if not command:
        return {"ok": True}
    key = (chat_id, message_id)
    listener = app.state.listener
    if listener is not None:
        try:
            accepted = await asyncio.to_thread(listener.reserve, key)
        except Exception as exc:
            logging.getLogger("uvicorn.error").warning("ANT: reservation failed (%s)", type(exc).__name__)
            raise HTTPException(status_code=503, detail="ANT not ready") from None
        if not accepted:
            return {"ok": True}
    elif memory_duplicate(key):
        return {"ok": True}

    print("ANT Phase 5 Chat: accepted text", flush=True)
    background_tasks.add_task(ordered_command, command, key, listener)
    return {"ok": True}
