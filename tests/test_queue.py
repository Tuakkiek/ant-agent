import os
import secrets
import unittest
from unittest.mock import Mock, patch
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor

import psycopg
from psycopg import sql
from fastapi.testclient import TestClient

from services.ai_store import Store, QueueFull
from services.ai_worker import Worker
from services.openrouter_client import AIError, Answer
from services.settings import Settings
from test_openrouter import settings,event


class TempStore(Store):
    def __init__(self,cfg,schema):
        super().__init__(cfg)
        self.schema=schema
    def connect(self,autocommit=False):
        c=super().connect(autocommit)
        c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
        if not autocommit:
            c.commit()
        return c


@unittest.skipUnless(os.getenv("ANT_TEST_DATABASE_URL"), "PostgreSQL test DB required")
class QueueTests(unittest.TestCase):
    def setUp(self):
        self.cfg=replace(settings(),database=os.environ["ANT_TEST_DATABASE_URL"])
        self.schema="or_test_"+secrets.token_hex(8)
        with psycopg.connect(self.cfg.database) as c:
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.drop)
        self.store=TempStore(self.cfg,self.schema)
        self.store.init()
        self.ai=Mock()
        self.ai.chat.side_effect=lambda history,text,**kwargs:Answer("Đáp "+text,"gen",self.cfg.model,20,10,0.001)
        self.push=Mock(return_value={"ok":True})
        self.worker=Worker(self.store,self.ai,self.push)

    def drop(self):
        with psycopg.connect(self.cfg.database) as c:
            c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))

    def read(self):
        with self.store.connect() as c:
            return c.execute("SELECT * FROM ant_ai_jobs ORDER BY id").fetchall()

    def step(self):
        self.worker.tick()
        self.worker.tick()

    def test_multiturn_restart_and_group_scope(self):
        self.store.enqueue("A","1","nhớ ANT-72948")
        self.step()
        self.worker=Worker(self.store,self.ai,self.push)
        self.store.init()
        self.store.enqueue("A","2","mã nào?")
        self.step()
        hist=self.ai.chat.call_args.args[0]
        self.assertIn("ANT-72948",hist[0]["content"])
        self.assertEqual(hist[1]["role"],"assistant")
        self.store.enqueue("G","3","chat nhóm")
        self.step()
        self.assertEqual(self.ai.chat.call_args.args[0],[])
        self.assertEqual(self.push.call_args.args[0],"A")
        self.store.enqueue("A","4","/reset")
        self.step()
        self.store.enqueue("A","5","mã?")
        self.step()
        self.assertEqual(self.ai.chat.call_args.args[0],[])
        self.assertIsNone(self.read()[0]["input_text"])
        self.assertEqual(self.read()[2]["input_text"],"chat nhóm")
        self.assertEqual(self.ai.chat.call_count,4)

    def test_six_turns_and_persisted_usage(self):
        for i in range(6):
            self.store.enqueue("A",str(i),f"lượt {i}")
            self.step()
        history=self.ai.chat.call_args.args[0]
        self.assertEqual(len(history),10)
        self.assertEqual(history[0]["content"],"lượt 0")
        self.assertEqual(history[-1]["content"],"Đáp lượt 4")
        item=self.read()[-1]
        self.assertEqual((item["prompt_tokens"],item["completion_tokens"]),(20,10))
        self.assertEqual(float(item["cost"]),0.001)
        self.assertEqual(item["model"],self.cfg.model)

    def test_concurrent_duplicate_and_old_webhook(self):
        with ThreadPoolExecutor(5) as p:
            results=list(p.map(lambda _:self.store.enqueue("A","dup","test"),range(10)))
        self.assertEqual(sum(results),1)
        self.step()
        self.assertFalse(self.store.enqueue("A","dup","test"))
        self.assertEqual(self.ai.chat.call_count,1)
        with self.store.connect() as c:
            c.execute("CREATE TABLE ant_jobs (chat_id text,message_id text)")
            c.execute("INSERT INTO ant_jobs VALUES ('A','legacy')")
        self.assertFalse(self.store.enqueue("A","legacy","test"))

    def test_crash_before_and_after_ai(self):
        self.store.enqueue("A","1","one")
        with self.store.worker_connection() as c:
            row=self.store.head(c)
            self.store.start_call(c,row)
        self.worker.tick()
        self.assertEqual(self.read()[0]["state"],"ready")
        self.assertEqual(self.read()[0]["attempts"],2)
        self.worker=Worker(self.store,self.ai,self.push)
        self.worker.tick()
        self.assertEqual(self.read()[0]["state"],"done")
        self.assertEqual(self.ai.chat.call_count,1)
        self.assertEqual(self.push.call_count,1)

    def test_inflight_zalo_never_replayed(self):
        self.store.enqueue("A","1","one")
        self.worker.tick()
        with self.store.worker_connection() as c:
            self.store.start_delivery(c,self.store.head(c))
        self.worker=Worker(self.store,self.ai,self.push)
        self.worker.tick()
        self.assertEqual(self.read()[0]["state"],"uncertain")
        self.push.assert_not_called()

    def test_zalo_timeout(self):
        self.store.enqueue("A","1","one")
        self.push.side_effect=TimeoutError()
        self.step()
        self.assertEqual(self.read()[0]["state"],"uncertain")
        self.worker.tick()
        self.assertEqual(self.push.call_count,1)

    def test_retry_persist_and_order(self):
        self.ai.chat.side_effect=[AIError("429",True,17),Answer("ok"),Answer("second")]
        self.store.enqueue("A","1","first")
        self.store.enqueue("A","2","second")
        self.worker.tick()
        self.assertEqual(self.read()[0]["attempts"],1)
        self.assertEqual(self.read()[0]["state"],"queued")
        self.worker.tick()
        self.assertEqual(self.ai.chat.call_count,1)
        with self.store.connect() as c:
            c.execute("UPDATE ant_ai_jobs SET due_at=now()")
        self.step()
        self.step()
        self.assertEqual([r["state"] for r in self.read()],["done","done"])
        self.assertEqual([r["attempts"] for r in self.read()],[2,1])
        self.assertEqual(self.push.call_count,2)

    def test_payment_failure_and_budget(self):
        self.ai.chat.side_effect=AIError("402")
        self.store.enqueue("A","1","hi")
        self.step()
        self.assertIn("hạn mức",self.push.call_args.args[1])
        self.assertEqual(self.read()[0]["attempts"],1)
        self.store.cfg=replace(self.cfg,daily_calls=1)
        self.worker=Worker(self.store,self.ai,self.push)
        self.store.enqueue("A","2","hi")
        self.step()
        self.assertIn("24 giờ",self.push.call_args.args[1])
        self.assertEqual(self.ai.chat.call_count,1)

    def test_queue_limit_and_oversize(self):
        self.store.cfg=replace(self.cfg,max_pending=1)
        self.store.enqueue("A","1","x"*6001)
        with self.assertRaises(QueueFull):
            self.store.enqueue("A","2","hi")
        self.step()
        self.ai.chat.assert_not_called()
        self.assertIn("6.000",self.push.call_args.args[1])

    def test_retention(self):
        self.store.enqueue("A","1","one")
        self.step()
        with self.store.connect() as c:
            c.execute("UPDATE ant_ai_jobs SET finished_at=now()-interval '8 days'")
        with self.store.worker_connection() as c:
            self.store.clean(c)
        self.assertIsNone(self.read()[0]["input_text"])
        self.assertFalse(self.store.enqueue("A","1","one"))

    def test_worker_lock(self):
        self.store.enqueue("A","1","one")
        with self.store.worker_connection() as c:
            self.assertIsNotNone(c)
            self.worker.tick()
            self.ai.chat.assert_not_called()
        self.step()
        self.assertEqual(self.ai.chat.call_count,1)

    def test_webhook_ack_and_access(self):
        import main
        with (patch.object(Settings,"load",return_value=self.cfg),
              patch.object(main,"Store",return_value=self.store),
              patch.object(main,"OpenRouter",return_value=self.ai),
              patch.object(main,"send_zalo_message",self.push),
              patch.object(Worker,"run",lambda w:w.stop.wait(20)),
              TestClient(main.app) as client):
            def post(data,secret="secret"):
                return client.post("/webhook",headers={"X-Bot-Api-Secret-Token":secret},json=data)
            self.assertEqual(client.get("/ready").json()["ai_provider"],"openrouter")
            self.assertEqual(post(event(),"bad").status_code,403)
            post(event(sender="wrong"))
            post(event(chat="G",type_="GROUP"))
            self.assertEqual(len(self.read()),0)
            self.assertEqual(post(event()).status_code,200)
            self.assertEqual(post(event()).status_code,200)
            self.ai.chat.assert_not_called()
            self.assertEqual(len(self.read()),1)
            main.app.state.worker.tick()
            main.app.state.worker.tick()
            self.assertEqual(self.push.call_args.args,("A","Đáp xin chào"))

    def test_extra_calls_usage_and_photo_cleanup(self):
        self.store.enqueue("A","photo","[Ảnh người dùng gửi] K70E","https://res.cloudinary.com/image.jpg")
        with self.store.worker_connection() as c:
            row=self.store.head(c)
            self.assertIsNotNone(row["photo_url"])
            self.assertEqual(self.store.start_call(c,row),1)
            self.assertTrue(self.store.reserve_extra(c,row))
            self.store.record_usage(c,row,{"request_id":"gen-test","model":"test/model",
                "prompt_tokens":30,"completion_tokens":10,"cost":.001,"web_search_requests":1})
            self.store.save_answer(c,row,Answer("test"))
            self.assertEqual(c.execute("SELECT count(*) AS n FROM ant_ai_calls").fetchone()["n"],2)
            self.assertEqual(c.execute("SELECT web_search_requests FROM ant_ai_usage").fetchone()["web_search_requests"],1)
        self.assertIsNone(self.read()[0]["photo_url"])
