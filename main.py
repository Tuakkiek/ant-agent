import os
import secrets

from fastapi import FastAPI, Request, HTTPException

app = FastAPI()

ADMIN_ID = os.environ["ADMIN_ID"]
GROUP_ID = os.environ["GROUP_ID"]
BOT_NAME = os.environ["BOT_NAME"]
WEBHOOK_SECRET = os.environ["ZALO_WEBHOOK_SECRET"]


@app.get("/")
def home():
    return {"status": "ANT is running"}


@app.post("/webhook")
async def webhook(request: Request):

    # Xác thực Webhook từ Zalo
    token = request.headers.get(
        "X-Bot-Api-Secret-Token", ""
    )

    if not secrets.compare_digest(token, WEBHOOK_SECRET):
        raise HTTPException(status_code=403)

    data = await request.json()

    message = data.get("message", {})
    chat = message.get("chat", {})
    sender = message.get("from", {})

    sender_id = sender.get("id")
    chat_id = chat.get("id")
    chat_type = chat.get("chat_type")
    text = message.get("text", "")

    # Xác thực người gửi
    if sender_id != ADMIN_ID:
        return {"ok": True}

    if chat_type == "PRIVATE":
        command = text.strip()

    elif chat_type == "GROUP":

        if chat_id != GROUP_ID:
            return {"ok": True}

        mention = f"@{BOT_NAME}"

        if not text.casefold().startswith(mention.casefold()):
            return {"ok": True}

        command = text[len(mention):].strip()

    else:
        return {"ok": True}

    print(f"Command: {command}", flush=True)

    return {"ok": True}