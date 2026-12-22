"""Gmail & Zalo giả lập. Mỗi bài chạy trên một schema PostgreSQL riêng."""
import base64
from email import policy
from email.parser import BytesParser
import os
import time
import unittest
from unittest.mock import Mock, patch

import test_pg
from services.gmail_listener import Listener
from services.gmail_service import send_task_to_dot
from services.mail_headers import field
from services.gmail_service import reply_to_dot


@unittest.skipUnless(os.getenv("ANT_TEST_DATABASE_URL"), "Cần PostgreSQL thử nghiệm")
class Phase5(unittest.TestCase):
    drop_temp = test_pg.Tests.drop_temp
    listener = test_pg.Tests.listener

    def setUp(self):
        test_pg.Tests.setUp(self)
        self.enterContext(patch.dict(os.environ, GMAIL_SENDER="me@example.org", DOT_EMAIL="bot@example.org"))
        self.threads = {}
        self.out = []
        self.count = 0
        self.stamp = int(time.time()*1000)
        self.header_calls = []
        def fetch(tid, token, *, metadata=False):
            thread = self.threads[tid]
            if metadata:
                self.header_calls.append(tid)
                return dict(id=tid, messages=[dict(m,payload={"headers":m["payload"]["headers"]})
                                              for m in thread["messages"]])
            return thread
        self.fetch = fetch
        self.enterContext(patch("services.gmail_listener.get_thread", self.fetch))
        self.enterContext(patch("services.gmail_service.get_access_token",return_value="fake"))
        self.enterContext(patch("requests.post",side_effect=self.send))
        self.restart()

    def restart(self):
        self.l = self.listener()
        self.l.store.init()

    def send(self, url, json, **kwargs):
        self.assertTrue(url.endswith("/messages/send"))
        msg = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(json["raw"]))
        self.assertEqual(msg["To"],"bot@example.org")
        num = str(len(self.out)+1)
        tid = json.get("threadId","t"+num)
        self.out.append((json,msg))
        p = test_pg.part("text/plain",msg.get_content())
        p["headers"] = [{"name":k,"value":str(v)} for k,v in msg.items()]
        p["headers"].append({"name":"Message-ID","value":f"<s{num}@test.org>"})
        self.stamp += 1
        item = dict(id="s"+num,threadId=tid,labelIds=["SENT"],internalDate=str(self.stamp),payload=p)
        self.threads.setdefault(tid,dict(id=tid,messages=[]))["messages"].append(item)
        result = Mock()
        result.json.return_value = dict(id=item["id"],threadId=tid)
        return result

    def answer(self, tid, body, auth="pass"):
        chain = self.threads[tid]["messages"]
        self.stamp += 1
        mid = "r"+str(self.stamp)
        m = test_pg.incoming(mid, body, auth=auth, ref="", timestamp=str(self.stamp))
        m["threadId"] = tid
        m["payload"]["headers"].extend([
            {"name":"Message-ID","value":f"<{mid}@test.org>"},
            {"name":"In-Reply-To","value":field(chain[-1],"Message-ID")}])
        chain.append(m)
        return f"<{mid}@test.org>"

    def ask(self, text):
        self.count += 1
        key = ('private-admin',str(self.count))
        self.assertTrue(self.l.reserve(key))
        prev = self.store.latest('send',self.l.address,self.l.admin)
        data = reply_to_dot(text,*prev) if prev else send_task_to_dot(text)
        self.store.track(key,data)

    def test_headers_only_no_old_text(self):
        self.ask("Giá mẫu này là bao nhiêu?")
        ref = self.answer("t1","Mẫu A hay mẫu B?")
        self.l.tick()
        self.restart()
        self.ask("Mẫu A nhé")
        raw,msg = self.out[1]
        self.assertEqual(self.header_calls,["t1"])
        self.assertEqual(raw["threadId"],"t1")
        self.assertEqual(msg["Subject"],self.out[0][1]["Subject"])
        self.assertEqual(msg["In-Reply-To"],ref)
        self.assertEqual(msg["References"],"<s1@test.org> "+ref)
        self.assertEqual(msg.get_content().strip(),"Mẫu A nhé")
        self.answer("t1","9 triệu")
        self.l.tick()
        self.assertEqual([c.args for c in self.push.call_args_list],
                         [('private-admin','Mẫu A hay mẫu B?'),('private-admin','9 triệu')])

    def test_no_reply_yet_and_late_replies(self):
        self.ask("Tin đầu")
        self.ask("Bổ sung")
        self.assertEqual(self.out[-1][1]["In-Reply-To"],"<s1@test.org>")
        self.answer("t1","Trả lời tin thứ hai")
        self.threads["t1"]["messages"].append(dict(test_pg.incoming("late","Bổ sung",ref="<s1@test.org>",
                    timestamp=str(self.stamp+1)),threadId="t1"))
        self.l.tick()
        self.assertEqual(self.push.call_count,2)
        self.ask("Tiếp")
        self.l.tick()
        self.assertEqual(self.push.call_count,2)

    def test_ignore_fake_sender(self):
        self.ask("Một")
        self.answer("t1","Giả",auth="fail")
        self.l.tick()
        self.push.assert_not_called()
        self.ask("Hai")
        self.assertEqual(self.out[-1][1]["In-Reply-To"],"<s1@test.org>")

    def test_expiry_starts_new_mail_and_no_tables(self):
        self.ask("Một")
        with self.store.db() as c:
            names=c.execute("SELECT tablename FROM pg_tables WHERE schemaname=current_schema()").fetchall()
            self.assertEqual({r[0] for r in names},{"ant_jobs","ant_deliveries"})
            c.execute("UPDATE ant_jobs SET created_at=now()-interval '25 hours'")
        self.ask("Hai")
        self.assertNotIn("threadId",self.out[-1][0])
        self.assertNotEqual(self.out[-1][1]["Subject"],self.out[0][1]["Subject"])

    def test_reject_swapped_mailbox(self):
        self.ask("Một")
        self.assertIsNone(self.store.latest("send",self.l.address,"other"))
        self.assertIsNone(self.store.latest("preview",self.l.address,self.l.admin))
        with patch.dict(os.environ,GMAIL_SENDER="other@example.org"):
            with self.assertRaises(ValueError):
                self.ask("Hai")
        self.assertEqual(len(self.out),1)

    def test_webhook_direct(self):
        from fastapi.testclient import TestClient
        settings = dict(ADMIN_ID="private-admin",GROUP_ID="G",BOT_NAME="Bot web",
                        ZALO_WEBHOOK_SECRET="test_only", ANT_REPLY_MODE="send")
        with patch.dict(os.environ,settings):
            import main
            with (patch.object(main,"ADMIN_ID","private-admin"),
                  patch.object(main,"GROUP_ID","G"),patch.object(main,"BOT_NAME","Bot web"),
                  patch.object(main,"WEBHOOK_SECRET","test_only"),
                  patch.object(main,"send_zalo_message",self.push),
                  patch("services.pg_store.Store.from_env",return_value=self.store),
                  patch.object(Listener,"run",lambda worker:worker.stop.wait(20)),
                  TestClient(main.app) as client):
                def post(mid,text,group=False):
                    response=client.post("/webhook",headers={"X-Bot-Api-Secret-Token":"test_only"},
                        json={"event_name":"message.text.received","message":{
                            "from":{"id":"private-admin"},
                            "chat":{"id":"G" if group else "private-admin","chat_type":"GROUP" if group else "PRIVATE"},
                            "text":text,"message_id":mid}})
                    self.assertEqual(response.status_code,200)
                self.assertEqual(client.get("/ready").json(),
                                 dict(status="ok",phase=5,chat="direct",mode="send",postgres="ok"))
                post("a","@Bot web Nhớ ANT-4827",True)
                self.push.assert_not_called()
                self.answer("t1","ĐÃ NHỚ")
                main.app.state.listener.tick()
                post("b","Mã nào?")
                post("b","Mã nào?")
                self.assertEqual(len(self.out),2)
                self.assertEqual(self.out[-1][1].get_content().strip(),"Mã nào?")
                self.assertEqual(self.out[-1][0].get("threadId"),"t1")
                self.answer("t1","ANT-4827")
                main.app.state.listener.tick()
                self.assertEqual([c.args for c in self.push.call_args_list],
                                 [('private-admin','ĐÃ NHỚ'),('private-admin','ANT-4827')])
