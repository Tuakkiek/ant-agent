"""Kiểm tra giao diện bên ngoài với HTTP giả lập, không cần OAuth thật."""
import base64
import os
import unittest
from email import policy
from email.parser import BytesParser
from unittest.mock import Mock, patch

from services.gmail_service import send_task_to_dot
from services.zalo_service import send_zalo_message


class Tests(unittest.TestCase):
    @patch.dict(os.environ, {"GMAIL_SENDER":"me@example.org", "DOT_EMAIL":"dot@example.org",
        "GOOGLE_CLIENT_ID":"mock","GOOGLE_CLIENT_SECRET":"mock","GOOGLE_REFRESH_TOKEN":"mock"})
    @patch("requests.post")
    def test_gmail(self, post):
        token = Mock()
        token.json.return_value={"access_token":"mock"}
        sent = Mock()
        sent.json.return_value={"id":"one","threadId":"thread"}
        post.side_effect=[token,sent,token,sent]
        subjects=set()
        for i in range(2):
            task="Chỉ xem thôi!\nGiữ nguyên 12/256."
            self.assertEqual(send_task_to_dot(task),sent.json.return_value)
            raw=post.call_args.kwargs["json"]["raw"]
            m=BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(raw))
            self.assertEqual(m["To"],"dot@example.org")
            self.assertEqual(m.get_content().replace("\r\n","\n").strip(),task)
            subjects.add(m["Subject"])
        self.assertEqual(len(subjects),2)

    @patch.dict(os.environ, {"ZALO_BOT_TOKEN":"mock"})
    @patch("requests.post")
    def test_zalo(self, post):
        post.return_value.json.return_value={"ok":True}
        self.assertEqual(send_zalo_message("admin","Đã nhận."),{"ok":True})
        self.assertEqual(post.call_args.kwargs["json"],{"chat_id":"admin","text":"Đã nhận."})
        post.return_value.json.return_value={"ok":False}
        with self.assertRaises(RuntimeError):
            send_zalo_message("admin","test")
