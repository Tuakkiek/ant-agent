
import os
import time
import json
import requests

from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("ZALO_BOT_TOKEN")

if not BOT_TOKEN:
    raise RuntimeError("ZALO_BOT_TOKEN is missing")

BASE_URL = (
    f"https://bot-api.zaloplatforms.com/bot{BOT_TOKEN}"
)


def get_updates():
    response = requests.post(
        f"{BASE_URL}/getUpdates",
        json={"timeout": 30},
        timeout=40
    )

    return response.json()


def main():
    print("ANT đang chạy...")
    print("Đang chờ tin nhắn Zalo...")

    while True:
        try:
            data = get_updates()

            if data.get("ok") and data.get("result"):
                print(
                    json.dumps(
                        data["result"],
                        ensure_ascii=False,
                        indent=4
                    )
                )
            else:
                time.sleep(1)

        except KeyboardInterrupt:
            print("\nBot đã dừng.")
            break

        except (requests.RequestException, ValueError):
            print("Lỗi kết nối hoặc dữ liệu API.")
            time.sleep(3)


if __name__ == "__main__":
    main()

