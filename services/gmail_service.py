"""Gmail API cho tài khoản ANT. Mỗi nhiệm vụ có tiêu đề riêng."""
import base64
import os
import secrets
from email.message import EmailMessage

import requests


def get_access_token():
    response = requests.post(
        "https://oauth2.googleapis.com/token",
        data={"client_id": os.environ["GOOGLE_CLIENT_ID"],
              "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
              "refresh_token": os.environ["GOOGLE_REFRESH_TOKEN"],
              "grant_type": "refresh_token"},
        timeout=15, allow_redirects=False)
    response.raise_for_status()
    return response.json()["access_token"]


def send_task_to_dot(task: str):
    msg = EmailMessage()
    msg["From"] = os.environ["GMAIL_SENDER"].strip()
    msg["To"] = os.environ["DOT_EMAIL"].strip()
    msg["Subject"] = "[ANT Agent] Nhiệm vụ mới " + secrets.token_hex(6)
    msg.set_content(task)
    data = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    response = requests.post(
        "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
        headers={"Authorization": "Bearer " + get_access_token()},
        json={"raw": data}, timeout=30, allow_redirects=False)
    response.raise_for_status()
    return response.json()
