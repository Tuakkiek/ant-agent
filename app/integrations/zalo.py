import os

import requests


def send_zalo_message(chat_id: str, text: str):
    url = "https://bot-api.zaloplatforms.com/bot" + os.environ["ZALO_BOT_TOKEN"] + "/sendMessage"
    response = requests.post(url, json={"chat_id": chat_id, "text": text},
                             timeout=15, allow_redirects=False)
    response.raise_for_status()
    result = response.json()
    if result.get("ok") is not True:
        raise RuntimeError("Zalo chưa xác nhận gửi tin.")
    return result
