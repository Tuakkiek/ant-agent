"""Gửi đúng phần văn bản mới của ADMIN tới một địa chỉ Dot cố định."""
import base64
import os
import secrets
from email.message import EmailMessage
from email.policy import SMTP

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
    return _send(task, get_access_token())


def reply_to_dot(task, sent_id, thread_id):
    from .gmail_listener import get_thread
    from .mail_headers import reply_headers
    token = get_access_token()
    thread = get_thread(thread_id, token, metadata=True)
    headers = reply_headers(thread, sent_id, thread_id,
                            os.environ["GMAIL_SENDER"].strip().lower(),
                            os.environ["DOT_EMAIL"].strip().lower())
    return _send(task, token, **headers)


def _send(task, token, *, thread_id=None, subject=None, parent=None, references=None):
    msg = EmailMessage(policy=SMTP.clone(max_line_length=998))
    msg["From"] = os.environ["GMAIL_SENDER"].strip()
    msg["To"] = os.environ["DOT_EMAIL"].strip()
    msg["Subject"] = subject or ("[ANT Agent] Trò chuyện " + secrets.token_hex(6))
    if thread_id:
        msg["In-Reply-To"] = parent
        msg["References"] = references
    msg.set_content(task)
    data = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    payload = {"raw": data}
    if thread_id:
        payload["threadId"] = thread_id
    response = requests.post(
        "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
        headers={"Authorization": "Bearer " + token},
        json=payload, timeout=30, allow_redirects=False)
    response.raise_for_status()
    return response.json()
