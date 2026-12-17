
import os
import requests

from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("ZALO_BOT_TOKEN")

if not BOT_TOKEN:
    raise RuntimeError("ZALO_BOT_TOKEN is missing")

BASE_URL = (
    f"https://bot-api.zaloplatforms.com/bot{BOT_TOKEN}"
)


def main():
    try:
        response = requests.post(
            f"{BASE_URL}/getMe",
            timeout=15
        )

        print("HTTP Status:", response.status_code)
        print(response.json())

    except requests.RequestException:
        print("Không thể kết nối Zalo Bot API.")


if __name__ == "__main__":
    main()
