
import os
import secrets
import time
from threading import Lock

from dotenv import load_dotenv
from fastapi import FastAPI, Request, HTTPException
from fastapi import BackgroundTasks

from services.gmail_service import send_task_to_dot
from services.zalo_service import send_zalo_message

load_dotenv()

app = FastAPI()

ADMIN_ID = os.environ["ADMIN_ID"]
GROUP_ID = os.environ["GROUP_ID"]
BOT_NAME = os.environ["BOT_NAME"]
WEBHOOK_SECRET = os.environ["ZALO_WEBHOOK_SECRET"]

processed_messages = {}
message_lock = Lock()


# Danh sách lệnh ANT hỗ trợ
COMMANDS = {
    "test dot": (
        "Mở Notepad trên máy tính Windows của anh, "
        "tạo tab mới và nhập ANT ZALO TEST SUCCESS."
    ),
    "check tin nhắn giúp anh": (
        "Check tin nhắn giúp anh theo toàn bộ "
        "Custom Instructions đã lưu. "
        "Kiểm tra đúng tin nhắn hôm nay trong nhóm "
        "BÁO GIÁ MÁY và Nội Bộ 3: Gửi ảnh máy. "
        "Thực hiện các công việc cập nhật website "
        "theo quy trình đã được phê duyệt."
    ),
}


@app.get("/")
def home():
    return {"status": "ANT is running"}


# Chống xử lý trùng tin nhắn trong vòng 24 giờ
def is_duplicate(message_id):
    now = time.monotonic()

    with message_lock:
        expired = [
            key for key, timestamp in processed_messages.items()
            if now - timestamp > 86400
        ]

        for key in expired:
            del processed_messages[key]

        if message_id in processed_messages:
            return True

        processed_messages[message_id] = now
        return False


# Phản hồi lại Zalo
def reply_zalo(chat_id, text):
    try:
        send_zalo_message(chat_id, text)
    except Exception as e:
        print(
            f"Zalo reply error: {type(e).__name__}",
            flush=True
        )


# Gửi nhiệm vụ đến Dot
def process_command(command, chat_id):

    task = COMMANDS.get(command.casefold())

    if not task:
        reply_zalo(
            chat_id,
            "ANT chưa hỗ trợ lệnh này."
        )
        return

    try:
        result = send_task_to_dot(task)

        print(
            f"Gmail sent successfully: {result.get('id')}",
            flush=True
        )

    except Exception as e:

        print(
            f"Gmail error: {type(e).__name__}",
            flush=True
        )

        reply_zalo(
            chat_id,
            "ANT chưa xác nhận được việc gửi nhiệm vụ. "
            "Vui lòng kiểm tra hệ thống trước khi gửi lại."
        )
        return

    reply_zalo(
        chat_id,
        "ANT đã gửi nhiệm vụ tới Dot thành công."
    )


@app.post("/webhook")
async def webhook(
    request: Request,
    background_tasks: BackgroundTasks
):

    # 1. Xác thực Webhook từ Zalo
    token = request.headers.get(
        "X-Bot-Api-Secret-Token", ""
    )

    if not secrets.compare_digest(token, WEBHOOK_SECRET):
        raise HTTPException(status_code=403)

    data = await request.json()

    # 2. Chỉ xử lý sự kiện tin nhắn văn bản
    if data.get("event_name") != "message.text.received":
        return {"ok": True}

    message = data.get("message", {})
    chat = message.get("chat", {})
    sender = message.get("from", {})

    sender_id = sender.get("id")
    chat_id = chat.get("id")
    chat_type = chat.get("chat_type")
    message_id = message.get("message_id")
    text = message.get("text", "")

    # 3. Bỏ qua tin nhắn của bot
    if sender.get("is_bot"):
        return {"ok": True}

    # 4. Xác thực ADMIN
    if sender_id != ADMIN_ID:
        return {"ok": True}

    if not isinstance(text, str):
        return {"ok": True}

    if not message_id or not chat_id:
        return {"ok": True}

    # 5. Nhận lệnh từ tin nhắn riêng
    if chat_type == "PRIVATE":
        command = text.strip()

    # 6. Nhận lệnh từ nhóm quản trị
    elif chat_type == "GROUP":

        if chat_id != GROUP_ID:
            return {"ok": True}

        mention = f"@{BOT_NAME}"

        if not text.casefold().startswith(
            mention.casefold()
        ):
            return {"ok": True}

        remaining = text[len(mention):]

        if remaining and not remaining[0].isspace():
            return {"ok": True}

        command = remaining.strip()

    else:
        return {"ok": True}

    # 7. Bỏ qua lệnh trống
    if not command:
        return {"ok": True}

    # 8. Chống xử lý trùng
    if is_duplicate((chat_id, message_id)):
        return {"ok": True}

    print(f"Received command: {command}", flush=True)

    # 9. Gửi nhiệm vụ tới Dot trong background
    background_tasks.add_task(
        process_command,
        command,
        chat_id
    )

    return {"ok": True}
