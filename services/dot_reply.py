"""Giải mã Gmail format=full. Chạy độc lập với file JSON bằng Python 3.12."""
import base64
import json
import re
from email.utils import parseaddr
from html.parser import HTMLParser


def header(part, name):
    for h in part.get("headers", []):
        if h.get("name", "").casefold() == name.casefold():
            return h.get("value", "").strip()
    return ""


def is_dot(message, address):
    """Kiểm tra mail đến, đúng From và kết quả DMARC của Gmail."""
    if {"SENT", "DRAFT", "SPAM", "TRASH"} & set(message.get("labelIds", [])):
        return False
    payload = message.get("payload", {})
    address = address.strip().lower()
    sender = parseaddr(header(payload, "From"))[1].lower()
    if sender != address or sender.count("@") != 1:
        return False
    domain = re.escape(address.split("@")[1])
    auth = header(payload, "Authentication-Results").lower()
    return bool(re.match(r"^mx\.google\.com\s*;", auth) and re.search(
        r"(?:^|;)\s*dmarc=pass\b[^;]*?\bheader\.from=" + domain + r"(?=\s|;|$)", auth))


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out = []
        self.hidden = 0
        self.quoted = False

    def handle_starttag(self, tag, attrs):
        classes = (dict(attrs).get("class") or "").split()
        if tag == "blockquote" or "gmail_quote" in classes or "gmail_attr" in classes:
            self.quoted = True
        if tag in ("script", "style", "head"):
            self.hidden += 1
        if tag in ("br", "p", "li", "tr", "div"):
            self.handle_data("\n" + ("• " if tag == "li" else ""))

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.hidden = max(0, self.hidden - 1)
        if tag in ("div", "p", "li", "tr"):
            self.handle_data("\n")

    def handle_data(self, data):
        if not self.hidden and not self.quoted:
            self.out.append(data)


def parts(part):
    mime = part.get("mimeType", "").lower().split(";")[0]
    if part.get("filename") or mime == "message/rfc822" or header(
            part, "Content-Disposition").lower().startswith("attachment"):
        return
    if mime in ("text/plain", "text/html") and part.get("body", {}).get("data"):
        yield part
    for child in part.get("parts", []):
        yield from parts(child)


def reply_text(message):
    """Chỉ chọn một bản nội dung, ưu tiên văn bản UTF-8 trước HTML."""
    options = sorted(parts(message.get("payload", {})),
                     key=lambda p: p["mimeType"].lower().startswith("text/html"))
    for part in options:
        raw = part["body"]["data"]
        text = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8", "replace")
        if part["mimeType"].lower().startswith("text/html"):
            parser = VisibleText()
            parser.feed(text)
            parser.close()
            text = "".join(parser.out)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        # Không cắt tại dấu --- đơn lẻ vì báo cáo có thể có nhiều phần.
        text = re.split(
            r"(?im)^[ \t]*(?:---\s*\n[ \t]*)?Sent by a (?:dot|\[dot\]\([^\n]*?\)), a personal assistant in ChatGPT\."
            r"|^[ \t]*(?:On [^\n]+ wrote:|Vào [^\n]+ đã viết:)[ \t]*$"
            r"|^[ \t]*>\s", text, maxsplit=1)[0].strip()
        if text:
            return re.sub(r"\n{3,}", "\n\n", text)
    return ""


if __name__ == "__main__":
    from argparse import ArgumentParser
    from pathlib import Path
    cli = ArgumentParser(description="Đọc riêng một phản hồi Gmail đã lưu. Không truy cập mạng.")
    cli.add_argument("file", type=Path)
    msg = json.loads(cli.parse_args().file.read_text(encoding="utf-8-sig"))
    if not msg.get("payload"):
        cli.error("Cần JSON của request 02, có payload.")
    print(reply_text(msg) or "Không tìm thấy văn bản trong thư.")
