"""Đọc các luồng Gmail do ANT vừa tạo. Chạy một worker, một replica."""
import logging
import os
import re
import time
from threading import Event, Thread
from urllib.parse import quote

from .dot_reply import header, is_dot, reply_text
from .pg_store import Store

LOG = logging.getLogger("uvicorn.error")
POLL = 30


def chunks(text):
    # Dưới 2.000 ký tự kể cả tiêu đề và emoji dùng hai đơn vị UTF-16.
    while text:
        if len(text) <= 940:
            yield text
            return
        pos = max(text.rfind("\n", 0, 941), text.rfind(" ", 0, 941))
        pos = pos if pos > 450 else 940
        yield text[:pos].rstrip()
        text = text[pos:].lstrip()


def replies(thread, sent_id, address):
    """Không xét thư trước mốc ANT gửi, kể cả khi trùng chủ đề."""
    rows = thread.get("messages", [])
    sent = next((m for m in rows if m.get("id") == sent_id and
                 "SENT" in m.get("labelIds", [])), None)
    if not sent:
        return
    marker = header(sent.get("payload", {}), "Message-ID")
    if not marker or not sent.get("internalDate"):
        return
    for m in sorted(rows, key=lambda row: int(row.get("internalDate", 0))):
        if (not m.get("id") or m.get("threadId") != thread.get("id")
                or int(m.get("internalDate", 0)) < int(sent["internalDate"])
                or not is_dot(m, address)):
            continue
        p = m.get("payload", {})
        refs = header(p, "References") + " " + header(p, "In-Reply-To")
        if marker in re.findall(r"<[^<>]+>", refs):
            yield m


class Listener:
    def __init__(self, mode, store, address, admin_id, get_token, fetch, push):
        if mode not in ("preview", "send") or not address or not admin_id:
            raise ValueError("Kiểm tra ANT_REPLY_MODE, DOT_EMAIL và ADMIN_ID.")
        self.mode, self.store = mode, store
        self.address, self.admin = address, admin_id
        self.get_token, self.fetch, self.push = get_token, fetch, push
        self.token, self.until = "", 0
        self.stop = Event()
        self.next_clean = 0
        self.worker = Thread(target=self.run, name="ant-gmail", daemon=True)

    def reserve(self, key):
        return self.store.reserve(key, self.mode, self.address, self.admin)

    def deliver(self, msg):
        mid = msg["id"]
        if self.store.done(mid):
            return
        body = reply_text(msg)
        if not body:
            LOG.warning("ANT: không đọc được nội dung một thư, kiểm tra Gmail.")
            return
        items = list(chunks(body))
        for i, text in enumerate(items, 1):
            # Đánh dấu trước khi gọi Zalo. Nếu mất kết nối, không tự phát lại.
            state = self.store.reserve_part(mid, i)
            if state == "ok":
                continue
            if state != "new":
                return
            if self.mode == "send":
                prefix = "Dot" if len(items) == 1 else f"Dot ({i}/{len(items)})"
                try:
                    outcome = self.push(self.admin, f"{prefix}\n{text}")
                    if not isinstance(outcome, dict) or outcome.get("ok") is not True:
                        raise RuntimeError("Chưa có xác nhận Zalo")
                except Exception as exc:
                    LOG.error("ANT: chưa xác nhận Zalo, kiểm tra thủ công (%s)", type(exc).__name__)
                    return
            self.store.mark_ok(mid, i)
        self.store.mark_ok(mid, 0)
        LOG.info("ANT: Dot reply %s, chars=%d, parts=%d", self.mode, len(body), len(items))

    def tick(self):
        if time.monotonic() >= self.next_clean:
            self.store.clean()
            self.next_clean = time.monotonic() + 600
        for _ in range(20):
            if self.stop.is_set():
                return
            job = self.store.claim(self.mode, self.address, self.admin)
            if not job:
                return
            sent, tid = job
            delay = POLL
            try:
                if time.monotonic() >= self.until:
                    self.token = self.get_token()
                    self.until = time.monotonic() + 45*60
                thread = self.fetch(tid, self.token)
                if thread.get("id") != tid:
                    raise ValueError("Sai luồng")
                for msg in replies(thread, sent, self.address):
                    self.deliver(msg)
                    delay = 300
            except Exception as exc:
                code = getattr(getattr(exc, "response", None), "status_code", None)
                if code == 401:
                    self.until = 0
                delay = 120
                LOG.warning("ANT: lỗi xử lý phản hồi (%s, HTTP %s)", type(exc).__name__, code)
            self.store.schedule(sent, delay)

    def run(self):
        LOG.info("ANT: Gmail listener %s", self.mode)
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception as exc:
                LOG.warning("ANT: listener tạm lỗi (%s)", type(exc).__name__)
            self.stop.wait(POLL)


def get_thread(tid, token):
    import requests
    url = "https://gmail.googleapis.com/gmail/v1/users/me/threads/" + quote(tid, safe="")
    response = requests.get(url, headers={"Authorization": f"Bearer {token}"},
                            params={"format": "full"}, timeout=20, allow_redirects=False)
    response.raise_for_status()
    return response.json()


def configured_listener(admin_id, group_id, push):
    mode = os.getenv("ANT_REPLY_MODE", "off").strip().lower()
    if mode == "off":
        return None
    from .gmail_service import get_access_token
    if admin_id == group_id:
        raise ValueError("ADMIN_ID không được trùng GROUP_ID.")
    listener = Listener(mode, Store.from_env(), os.environ["DOT_EMAIL"].strip().lower(),
                        admin_id, get_access_token, get_thread, push)
    listener.store.init()
    LOG.info("ANT: PostgreSQL ready")
    return listener
