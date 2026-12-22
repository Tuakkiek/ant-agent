"""Chỉ dùng tiêu đề và mã thư. Không trích văn bản cuộc trò chuyện."""
from email.header import decode_header, make_header
from email.utils import parseaddr
import re

from .dot_reply import header, is_dot

ID = re.compile(r"<[^<>\s@]+@[^<>\s@]+>")


def field(m, name):
    return header(m.get("payload", {}), name)


def marker(m):
    v = field(m, "Message-ID")
    return v if ID.fullmatch(v) and len(v) < 850 else ""


def received(thread, sent_ids, dot):
    """Đi từ các thư ANT đã gửi tới phản hồi liên quan, kể cả thư đến muộn."""
    known = set()
    for m in sorted(thread.get("messages", []), key=lambda x: int(x.get("internalDate", 0))):
        labels = set(m.get("labelIds", []))
        if (not m.get("id") or not m.get("internalDate") or m.get("threadId") != thread.get("id")
                or labels & {"DRAFT", "TRASH", "SPAM"}):
            continue
        if "SENT" in labels:
            if m["id"] in sent_ids and marker(m):
                known.add(marker(m))
            continue
        if not known or not is_dot(m, dot):
            continue
        refs = field(m, "References") + " " + field(m, "In-Reply-To")
        if known.intersection(ID.findall(refs)):
            if marker(m):
                known.add(marker(m))
            yield m


def reply_headers(thread, sent_id, tid, sender, dot):
    if thread.get("id") != tid:
        raise ValueError("Sai luồng Gmail")
    sent = next((x for x in thread.get("messages", []) if x.get("id") == sent_id), None)
    if (not sent or sent.get("threadId") != tid or not marker(sent)
            or "SENT" not in sent.get("labelIds", [])
            or {"DRAFT","TRASH","SPAM"} & set(sent.get("labelIds", []))
            or parseaddr(field(sent, "From"))[1].lower() != sender
            or parseaddr(field(sent, "To"))[1].lower() != dot):
        raise ValueError("Không xác minh được thư gửi")
    subject = str(make_header(decode_header(field(sent, "Subject"))))
    if not subject.startswith("[ANT Agent] ") or "\n" in subject or "\r" in subject:
        raise ValueError("Tiêu đề không hợp lệ")
    parent = sent
    for m in received(thread, {sent_id}, dot):
        if marker(m):
            parent = m
    refs = ID.findall(field(sent, "References") or field(sent, "In-Reply-To"))
    refs = list(dict.fromkeys([r for r in refs if len(r) < 850] + [marker(sent), marker(parent)]))
    if len(refs) > 20:
        refs = refs[:1] + refs[-19:]
    return dict(subject=subject, thread_id=tid, parent=marker(parent), references=" ".join(refs))
