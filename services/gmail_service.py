import os
import base64
import requests

from email.message import EmailMessage
from dotenv import load_dotenv

load_dotenv()


def get_access_token():
    response = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": os.environ["GOOGLE_CLIENT_ID"],
            "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
            "refresh_token": os.environ["GOOGLE_REFRESH_TOKEN"],
            "grant_type": "refresh_token"
        },
        timeout=15
    )

    response.raise_for_status()

    return response.json()["access_token"]


def send_task_to_dot(task: str):
    access_token = get_access_token()

    message = EmailMessage()

    message["From"] = os.environ["GMAIL_SENDER"]
    message["To"] = os.environ["DOT_EMAIL"]
    message["Subject"] = "[ANT Agent] Nhiệm vụ mới"

    message.set_content(task)

    raw = base64.urlsafe_b64encode(
        message.as_bytes()
    ).decode("ascii")

    response = requests.post(
        "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json"
        },
        json={"raw": raw},
        timeout=30
    )

    response.raise_for_status()

    return response.json()