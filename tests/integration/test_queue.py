import os
import secrets
import unittest
from unittest.mock import Mock, patch
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor

import psycopg
from psycopg import sql
from fastapi.testclient import TestClient

from app.common.exceptions import QueueFull
from app.modules.jobs.repository import Store
from app.modules.ai.worker import Worker
from app.common.exceptions import AIError
from app.modules.ai.schema import Answer
from app.core.config import Settings
from tests.unit.test_openrouter import settings,event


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
        self.ai.status.return_value={"primary":{"provider":"gwai"},"fallback":{"provider":"openrouter"}}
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

    def release_images(self):
        with self.store.connect() as c:
            c.execute("UPDATE ant_ai_jobs SET due_at=now()-interval '1 second' WHERE kind='vision_album'")
            c.execute("UPDATE ant_ai_image_groups SET due_at=now()-interval '1 second'")

    def assert_single_album(self, album_id):
        urls = [f"https://photo-stal-36.zdn.vn/{i}.jpg" for i in range(6)]
        for i, url in enumerate(urls):
            self.assertTrue(self.store.enqueue_image("A", str(i), "[Ảnh người dùng gửi]", url, album_id))
        self.assertEqual(len(self.read()), 1)
        self.worker.tick()
        self.ai.chat.assert_not_called()
        self.push.assert_not_called()
        self.assertFalse(self.store.enqueue_image("A", "0", "duplicate", urls[0], album_id))
        self.release_images()
        self.step()
        self.ai.chat.assert_called_once()
        self.assertEqual(self.ai.chat.call_args.kwargs["photo_urls"], urls)
        self.push.assert_called_once()
        self.assertEqual(self.read()[0]["state"], "done")
        # Redelivered events remain deduplicated after URLs have been erased.
        self.assertFalse(self.store.enqueue_image("A", "0", "duplicate", urls[0], album_id))
        with self.store.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) AS n FROM ant_ai_calls").fetchone()["n"], 1)
            self.assertEqual(c.execute("SELECT state FROM ant_ai_image_groups").fetchone()["state"], "closed")
            self.assertTrue(all(row["photo_url"] == "" for row in c.execute(
                "SELECT photo_url FROM ant_ai_image_members").fetchall()))

    def test_six_images_without_album_id_produce_one_report(self):
        self.assert_single_album("")

    def test_six_images_with_album_id_produce_one_report(self):
        self.assert_single_album("zalo-album")

    def test_concurrent_repeated_image_webhooks_keep_one_group(self):
        def enqueue(i):
            return self.store.enqueue_image("A", str(i), "", f"https://photo.zdn.vn/{i}.jpg")
        with ThreadPoolExecutor(6) as pool:
            accepted = list(pool.map(enqueue, [0, 1, 2, 3, 4, 5] * 2))
        self.assertEqual(sum(accepted), 6)
        self.assertEqual(len(self.read()), 1)
        self.release_images()
        self.step()
        self.ai.chat.assert_called_once()
        self.assertEqual(len(self.ai.chat.call_args.kwargs["photo_urls"]), 6)
        self.push.assert_called_once()

    def test_caption_and_restart_preserve_album(self):
        self.store.enqueue_image("A", "1", "", "https://photo.zdn.vn/1.jpg")
        self.store.enqueue_image("A", "2", "", "https://photo.zdn.vn/2.jpg")
        self.assertFalse(self.store.attach_image_context("G", "other chat"))
        self.assertTrue(self.store.attach_image_context("A", "Nhận diện cả bộ ảnh"))
        self.store.init()
        self.worker = Worker(self.store, self.ai, self.push)
        self.release_images()
        self.step()
        self.ai.chat.assert_called_once()
        self.assertIn("Nhận diện cả bộ ảnh", self.ai.chat.call_args.args[1])
        self.assertEqual(len(self.ai.chat.call_args.kwargs["photo_urls"]), 2)
        self.push.assert_called_once()
        self.assertFalse(self.store.attach_image_context("A", "later chat"))

    def test_new_image_extends_wait_even_after_worker_reads_head(self):
        self.store.enqueue_image("A", "1", "", "https://photo.zdn.vn/1.jpg", "album")
        self.release_images()
        with self.store.worker_connection() as c:
            stale_row = self.store.head(c)
            self.assertIsNotNone(stale_row)
            self.store.enqueue_image("A", "2", "", "https://photo.zdn.vn/2.jpg", "album")
            self.worker.generate(c, stale_row)
        self.ai.chat.assert_not_called()
        self.assertEqual(self.read()[0]["attempts"], 0)
        with self.store.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) AS n FROM ant_ai_calls").fetchone()["n"], 0)
        self.release_images()
        self.step()
        self.ai.chat.assert_called_once()
        self.assertEqual(len(self.ai.chat.call_args.kwargs["photo_urls"]), 2)

    def test_album_retry_preserves_all_images_and_sends_once(self):
        self.ai.chat.side_effect = [AIError("network", True), Answer("Một báo cáo cho cả album")]
        self.store.enqueue_image("A", "1", "", "https://photo.zdn.vn/1.jpg")
        self.store.enqueue_image("A", "2", "", "https://photo.zdn.vn/2.jpg")
        self.release_images()
        self.worker.tick()
        self.push.assert_not_called()
        with self.store.connect() as c:
            self.assertEqual(c.execute("SELECT state FROM ant_ai_image_groups").fetchone()["state"], "processing")
            self.assertTrue(all(row["photo_url"] for row in c.execute(
                "SELECT photo_url FROM ant_ai_image_members").fetchall()))
        self.release_images()
        self.step()
        self.assertEqual(self.ai.chat.call_count, 2)
        for call in self.ai.chat.call_args_list:
            self.assertEqual(len(call.kwargs["photo_urls"]), 2)
        self.push.assert_called_once_with("A", "Một báo cáo cho cả album")

    def test_album_failure_closes_group_and_clears_urls(self):
        self.ai.chat.side_effect = AIError("image_download")
        self.store.enqueue_image("A", "1", "", "https://photo.zdn.vn/1.jpg")
        self.release_images()
        self.step()
        self.push.assert_called_once()
        with self.store.connect() as c:
            self.assertEqual(c.execute("SELECT state FROM ant_ai_image_groups").fetchone()["state"], "closed")
            self.assertEqual(c.execute("SELECT photo_url FROM ant_ai_image_members").fetchone()["photo_url"], "")

    def test_album_groups_are_scoped_to_chat(self):
        self.store.enqueue_image("A", "1", "", "https://photo.zdn.vn/1.jpg", "same-album")
        self.store.enqueue_image("G", "2", "", "https://photo.zdn.vn/2.jpg", "same-album")
        self.assertEqual(len(self.read()), 2)
        self.release_images()
        self.step()
        self.step()
        self.assertEqual(self.ai.chat.call_count, 2)
        self.assertEqual([call.kwargs["photo_urls"] for call in self.ai.chat.call_args_list],
                         [["https://photo.zdn.vn/1.jpg"], ["https://photo.zdn.vn/2.jpg"]])

    def test_webhook_groups_images_without_album_id(self):
        from app import main
        from app.core import lifespan as app_lifespan
        with (patch.object(Settings, "load", return_value=self.cfg),
              patch.object(app_lifespan, "Store", return_value=self.store),
              patch.object(app_lifespan, "GWAIChat", return_value=self.ai),
              patch.object(app_lifespan, "send_zalo_message", self.push),
              patch.object(Worker, "run", lambda w: w.stop.wait(20)),
              TestClient(main.app) as client):
            for i in range(6):
                data = event(mid=str(i))
                data["event_name"] = "message.image.received"
                data["message"].pop("text")
                data["message"]["photo_url"] = f"https://photo.zdn.vn/{i}.jpg"
                for _ in range(2):
                    response = client.post("/webhook", headers={"X-Bot-Api-Secret-Token": "secret"}, json=data)
                    self.assertEqual(response.status_code, 200)
            self.assertEqual(len(self.read()), 1)
            self.ai.chat.assert_not_called()
            self.release_images()
            main.app.state.worker.tick()
            main.app.state.worker.tick()
            self.ai.chat.assert_called_once()
            self.assertEqual(len(self.ai.chat.call_args.kwargs["photo_urls"]), 6)
            self.push.assert_called_once()

    def test_reset_is_not_consumed_as_image_caption(self):
        from app import main
        from app.core import lifespan as app_lifespan
        self.store.enqueue_image("A", "photo", "", "https://photo.zdn.vn/1.jpg")
        with (patch.object(Settings, "load", return_value=self.cfg),
              patch.object(app_lifespan, "Store", return_value=self.store),
              patch.object(app_lifespan, "GWAIChat", return_value=self.ai),
              patch.object(app_lifespan, "send_zalo_message", self.push),
              patch.object(Worker, "run", lambda w: w.stop.wait(20)),
              TestClient(main.app) as client):
            response = client.post("/webhook", headers={"X-Bot-Api-Secret-Token": "secret"},
                                   json=event(mid="reset", text="/reset"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual([row["kind"] for row in self.read()], ["vision_album", "reset"])
            with self.store.connect() as c:
                self.assertNotIn("/reset", c.execute(
                    "SELECT context_text FROM ant_ai_image_groups").fetchone()["context_text"])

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
        from app import main
        from app.core import lifespan as app_lifespan
        with (patch.object(Settings,"load",return_value=self.cfg),
              patch.object(app_lifespan,"Store",return_value=self.store),
              patch.object(app_lifespan,"GWAIChat",return_value=self.ai),
              patch.object(app_lifespan,"send_zalo_message",self.push),
              patch.object(Worker,"run",lambda w:w.stop.wait(20)),
              TestClient(main.app) as client):
            def post(data,secret="secret"):
                return client.post("/webhook",headers={"X-Bot-Api-Secret-Token":secret},json=data)
            self.ai.status.return_value={"primary":{"provider":"gwai"},"fallback":{"provider":"openrouter"}}
            self.assertEqual(client.get("/ready").json()["ai_provider"],"gwai")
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

    def test_provider_migration_preserves_legacy_rows_and_unrelated_tables(self):
        self.store.enqueue("A", "legacy-provider", "keep this input")
        with self.store.connect() as c:
            c.execute("CREATE TABLE untouched_inventory (name text)")
            c.execute("INSERT INTO untouched_inventory VALUES ('existing device')")
            c.execute("""INSERT INTO ant_ai_usage(job_id,admin_id,model,cost)
                         VALUES (1,'A','legacy-model',0.125)""")
            for table in ("ant_ai_jobs", "ant_ai_usage"):
                c.execute(f"ALTER TABLE {table} DROP COLUMN provider, DROP COLUMN cost_unit")
            c.execute("""ALTER TABLE ant_ai_usage DROP COLUMN status, DROP COLUMN error_code,
                         DROP COLUMN fallback_reason, DROP COLUMN purpose""")
        self.store.init()
        self.store.init()  # Repeated startup is safe.
        with self.store.connect() as c:
            row = c.execute("SELECT * FROM ant_ai_usage").fetchone()
            self.assertEqual((row["provider"], row["cost_unit"], row["status"]), ("openrouter", "USD", "success"))
            self.assertEqual(float(row["cost"]), .125)
            self.assertEqual(c.execute("SELECT name FROM untouched_inventory").fetchone()["name"], "existing device")
        self.assertEqual(self.read()[0]["input_text"], "keep this input")

    def test_router_persists_fallback_and_separate_currency_usage(self):
        import requests
        from tests.unit.test_ai_router import create, gateway
        from tests.unit.test_engine import response
        from app.modules.catalog.service import catalog_preview
        config = replace(self.cfg, gwai_api_key="gateway-test-key", search_enabled=False, catalog_mode="mock")
        block = {"type": "tool_use", "id": "price-1", "name": "get_product_price",
                 "input": {"model": "Redmi K90", "ram_gb": 12, "storage_gb": 256}}
        router, _, _, _ = create([gateway(blocks=[block], stop="tool_use"), requests.Timeout()],
                                  [response({"content": "giá mock"})], config=config)
        self.store.cfg = config
        self.worker = Worker(self.store, router, self.push)
        self.store.enqueue("A", "dual-provider", "giá K90")
        with patch("app.modules.ai.legacy_service.catalog_preview", wraps=catalog_preview) as catalog:
            self.step()
        catalog.assert_called_once()
        self.push.assert_called_once()
        with self.store.connect() as c:
            rows = c.execute("SELECT * FROM ant_ai_usage ORDER BY id").fetchall()
            self.assertEqual([r["provider"] for r in rows], ["gwai", "gwai", "openrouter"])
            self.assertEqual([r["cost_unit"] for r in rows], ["GWAI_CREDIT", "GWAI_UNKNOWN", "USD"])
            self.assertEqual(rows[-1]["fallback_reason"], "timeout")
            self.assertEqual(rows[1]["status"], "error")
            self.assertEqual(c.execute("SELECT count(*) AS n FROM ant_ai_calls").fetchone()["n"], 3)
        row = self.read()[0]
        self.assertEqual((row["state"], row["provider"]), ("done", "openrouter"))
        self.assertIsNone(row["cost"])
        router.close()
