import base64
import os
import secrets
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from psycopg import sql
from services.pg_store import Store
import unittest

from unittest.mock import Mock, patch

from services.dot_reply import reply_text
from services.gmail_listener import Listener, chunks


def part(mime, text):
    data = base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")
    return {"mimeType": mime, "body": {"data": data}}


def incoming(mid, text="Đã cập nhật 49/53 ảnh", sender="bot@example.org",
             auth="pass", ref="<job@test>", timestamp="200"):
    head = {"From": "Dot <" + sender + ">", "References": ref,
            "Authentication-Results": "mx.google.com; dmarc=" + auth + " header.from=example.org"}
    return {"id": mid, "threadId": "t", "internalDate": timestamp, "labelIds": ["INBOX"],
            "payload": {"headers": [{"name": k, "value": v} for k, v in head.items()],
                        "mimeType": "multipart/alternative",
                        "parts": [part("text/html", "<div>HTML</div>"), part("text/plain", text)]}}


class TempStore(Store):
    """Mỗi kiểm thử dùng một schema riêng, không ghi vào public."""
    def __init__(self, dsn, schema):
        super().__init__(dsn)
        self.schema = sql.Identifier(schema)

    @contextmanager
    def db(self):
        with super().db() as c:
            c.execute(sql.SQL("SET LOCAL search_path TO {}").format(self.schema))
            yield c


@unittest.skipUnless(os.getenv("ANT_TEST_DATABASE_URL"), "Cần PostgreSQL thử nghiệm")
class Tests(unittest.TestCase):
    def setUp(self):
        self.dsn = os.environ["ANT_TEST_DATABASE_URL"]
        self.schema = "ant_test_" + secrets.token_hex(8)
        self.store = TempStore(self.dsn, self.schema)
        with Store(self.dsn).db() as c:
            c.execute(sql.SQL("CREATE SCHEMA {}").format(self.store.schema))
        self.addCleanup(self.drop_temp)
        self.store.init()
        self.key = ("group", "msg")
        self.sent = {"id": "s", "threadId": "t", "labelIds": ["SENT"], "internalDate": "100",
                     "payload": {"headers": [{"name":"Message-ID","value":"<job@test>"}]}}
        self.rows = [self.sent, incoming("r")]
        self.fetch = Mock(return_value={"id":"t","messages":self.rows})
        self.push = Mock(return_value={"ok":True})
        self.l = self.listener()

    def drop_temp(self):
        with Store(self.dsn).db() as c:
            c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(self.store.schema))

    def listener(self, mode="send"):
        return Listener(mode,TempStore(self.dsn,self.schema),"bot@example.org","private-admin",
                        lambda: "fake", self.fetch, self.push)

    def run_job(self):
        self.l.reserve(self.key)
        self.store.track(self.key, self.sent)
        self.l.tick()

    def test_signature(self):
        raw = "Đã xong 😃\r\n---\r\nSent by a dot, a personal assistant in ChatGPT.\r\nOn Sat wrote:\n> old"
        self.assertEqual(reply_text(incoming("a", raw)), "Đã xong 😃")

    def test_html(self):
        m = incoming("m")
        m["payload"]["parts"] = [part("text/html", '<div>Tốt &amp; đẹp</div><div class="gmail_quote">old</div>')]
        self.assertEqual(reply_text(m), "Tốt & đẹp")

    def test_no_attachment(self):
        m = incoming("m")
        m["payload"]["parts"].insert(0, dict(part("text/plain", "file"), filename="test.txt"))
        self.assertEqual(reply_text(m), "Đã cập nhật 49/53 ảnh")

    def test_inactive(self):
        self.l.tick()
        self.fetch.assert_not_called()

    def test_private(self):
        self.run_job()
        self.push.assert_called_once_with("private-admin", "Dot\nĐã cập nhật 49/53 ảnh")

    def test_multiple_and_restart(self):
        self.run_job()
        self.rows.append(incoming("r2", "Bổ sung"))
        with self.store.db() as c:
            c.execute("UPDATE ant_jobs SET due_at=now()")
        self.listener().tick()
        self.assertEqual(self.push.call_count, 2)
        self.push.assert_called_with("private-admin", "Dot\nBổ sung")

    def test_reject_others(self):
        self.rows[1:] = [incoming("a", sender="foo@example.org"), incoming("b", auth="fail"),
                         incoming("c", ref="<other@test>"), incoming("d", timestamp="90"),
                         dict(incoming("e"), labelIds=["SENT"]), dict(incoming("f"), labelIds=["SPAM"]),
                         dict(incoming("g"), threadId="unrelated")]
        self.run_job()
        self.push.assert_not_called()

    def test_preview_no_replay(self):
        self.l = self.listener("preview")
        self.run_job()
        with self.store.db() as c:
            c.execute("UPDATE ant_jobs SET due_at=now()")
        self.listener("send").tick()
        self.push.assert_not_called()
        self.fetch.assert_called_once()

    def test_ambiguous_zalo(self):
        self.push.side_effect = TimeoutError()
        self.run_job()
        self.l.deliver(self.rows[1])
        self.push.assert_called_once()

    def test_split(self):
        long = "📷" * 4200
        pieces = list(chunks(long))
        self.assertEqual("".join(pieces),long)
        self.assertTrue(all(len(s.encode("utf-16-le"))//2 < 1950 for s in pieces))

    def test_expiry(self):
        self.l.reserve(self.key)
        self.store.track(self.key, self.sent)
        with self.store.db() as c:
            c.execute("UPDATE ant_jobs SET created_at=now()-interval '25 hours'")
        self.l.tick()
        self.fetch.assert_not_called()


    def test_parallel_webhooks(self):
        with ThreadPoolExecutor(5) as pool:
            results = list(pool.map(self.l.reserve,[self.key]*10))
        self.assertEqual(sum(results),1)
        self.assertFalse(self.listener().reserve(self.key))

    def test_only_one_worker(self):
        self.l.reserve(self.key)
        self.store.track(self.key,self.sent)
        def take(_):
            return self.store.claim("send",self.l.address,self.l.admin)
        with ThreadPoolExecutor(4) as pool:
            jobs = list(pool.map(take,range(4)))
        self.assertEqual([j for j in jobs if j],[("s","t")])

    def test_parallel_delivery(self):
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(self.l.deliver,[self.rows[1]]*4))
        self.push.assert_called_once()

    def test_restart_before_reply(self):
        self.l.reserve(self.key)
        self.store.track(self.key,self.sent)
        self.store.init()
        self.listener().tick()
        self.push.assert_called_once()

    def test_cleanup_delivery(self):
        self.run_job()
        with self.store.db() as c:
            c.execute("UPDATE ant_deliveries SET created_at=now()-interval '49 hours'")
        self.store.clean()
        self.assertFalse(self.store.done("r"))

    def test_token_expired(self):
        err=RuntimeError("fake")
        err.response=Mock(status_code=401)
        self.fetch.side_effect=err
        self.run_job()
        self.assertEqual(self.l.until,0)
        self.push.assert_not_called()

    def test_webhook(self):
        from fastapi.testclient import TestClient
        env = dict(ADMIN_ID="A",GROUP_ID="G",BOT_NAME="Bot web",ZALO_WEBHOOK_SECRET="test_only",
                   ANT_REPLY_MODE="preview",DOT_EMAIL="bot@example.org")
        with patch.dict(os.environ, env):
            import main
            with (patch.object(Store,"from_env",return_value=self.store),
                  patch.object(main,"ADMIN_ID","A"),patch.object(main,"GROUP_ID","G"),
                  patch.object(main,"BOT_NAME","Bot web"),patch.object(main,"WEBHOOK_SECRET","test_only"),
                  patch.object(main,"send_task_to_dot",return_value=self.sent) as gmail,
                  patch.object(main,"send_zalo_message") as zalo,
                  patch("services.gmail_service.get_access_token",return_value="fake"),
                  patch("services.gmail_listener.get_thread",self.fetch),
                  TestClient(main.app) as client):
                def post(uid="A",chat="G",text="@Bot web Chỉ xem!",token="test_only"):
                    return client.post("/webhook",headers={"X-Bot-Api-Secret-Token":token},
                        json={"event_name":"message.text.received","message":{
                            "from":{"id":uid},"chat":{"id":chat,"chat_type":"GROUP"},
                            "text":text,"message_id":"123"}})
                self.assertEqual(client.get("/ready").json()["postgres"], "ok")
                self.assertEqual(post(token="bad").status_code,403)
                post(uid="other")
                post(chat="not-this-group")
                post(text="missing mention")
                gmail.assert_not_called()
                self.assertEqual(post().status_code,200)
                self.assertEqual(post().status_code,200)
                gmail.assert_called_once_with("Chỉ xem!")
                zalo.assert_called_once_with("G","ANT đã gửi email tới Dot.")
                with self.store.db() as c:
                    self.assertEqual(c.execute("SELECT state,thread_id,mode FROM ant_jobs").fetchall(),
                                     [("watching","t","preview")])
                with patch.object(self.store,"reserve",side_effect=TimeoutError()):
                    self.assertEqual(post().status_code,503)
                    gmail.assert_called_once()


if __name__ == "__main__":
    unittest.main()
