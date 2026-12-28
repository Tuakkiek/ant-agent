"""Exercise the assembled HTTP boundary without DB or paid provider calls."""
import time
import unittest
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.dependencies import get_settings, get_store, get_worker
from app.api.v1.router import router
from app.common.constants import MAX_WEBHOOK_BYTES
from app.common.exceptions import QueueFull
from tests.unit.test_openrouter import event, settings


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.cfg = settings()
        self.store = Mock()
        self.store.attach_image_context.return_value = False
        self.store.enqueue.return_value = True
        self.worker = Mock()
        self.worker.last_heartbeat = time.monotonic()
        self.worker.thread.is_alive.return_value = True
        self.worker.client.status.return_value = {"gwai": "configured"}
        application = FastAPI()
        application.include_router(router)
        application.dependency_overrides.update({
            get_settings: lambda: self.cfg,
            get_store: lambda: self.store,
            get_worker: lambda: self.worker,
        })
        self.client = TestClient(application)
        self.addCleanup(self.client.close)

    def post(self, data=None, **kwargs):
        return self.client.post(
            "/webhook", headers={"X-Bot-Api-Secret-Token": "secret"},
            **({"json": data} if data is not None else kwargs),
        )

    def test_existing_urls_and_compatibility_entry_point(self):
        import main
        from app.main import app

        self.assertIs(main.app, app)
        self.assertEqual(self.client.get("/").json(), {"status": "ANT is running"})
        self.assertEqual(self.client.get("/ready").status_code, 200)
        paths = set(app.openapi()["paths"])
        self.assertTrue({"/", "/ready", "/webhook"}.issubset(paths))

    def test_secret_rejected_before_admission(self):
        for headers in ({}, {"X-Bot-Api-Secret-Token": "wrong"}):
            with self.subTest(headers=headers):
                response = self.client.post("/webhook", json=event(), headers=headers)
                self.assertEqual(response.status_code, 403)
        self.store.enqueue.assert_not_called()
        self.worker.wake.set.assert_not_called()

    def test_invalid_json_and_oversize_body(self):
        self.assertEqual(self.post(content=b"{").status_code, 400)
        self.assertEqual(self.post(content=b"x" * (MAX_WEBHOOK_BYTES + 1)).status_code, 413)
        self.store.enqueue.assert_not_called()

    def test_unsupported_events_and_sender_are_acknowledged_without_queueing(self):
        for data in ([], {"event_name": "unknown"}, event(sender="another-admin")):
            with self.subTest(data=data):
                self.assertEqual(self.post(data).json(), {"ok": True})
        self.store.enqueue.assert_not_called()

    def test_text_is_persisted_before_worker_is_woken(self):
        calls = Mock()
        calls.attach_mock(self.store, "store")
        calls.attach_mock(self.worker, "worker")
        self.assertEqual(self.post(event()).json(), {"ok": True})
        self.store.enqueue.assert_called_once_with("A", "1", "xin chào")
        names = [call[0] for call in calls.mock_calls]
        self.assertLess(names.index("store.enqueue"), names.index("worker.wake.set"))
        self.worker.client.chat.assert_not_called()

    def test_duplicate_does_not_wake_worker(self):
        self.store.enqueue.return_value = False
        self.assertEqual(self.post(event()).json(), {"ok": True})
        self.worker.wake.set.assert_not_called()

    def test_caption_attaches_to_open_image_group(self):
        self.store.attach_image_context.return_value = True
        self.assertEqual(self.post(event(text="đọc ảnh này")).status_code, 200)
        self.store.attach_image_context.assert_called_once_with("A", "đọc ảnh này")
        self.store.enqueue.assert_not_called()
        self.worker.wake.set.assert_called_once()

    def test_reset_is_always_queued_separately(self):
        self.store.attach_image_context.return_value = True
        self.assertEqual(self.post(event(text="/reset")).status_code, 200)
        self.store.attach_image_context.assert_not_called()
        self.store.enqueue.assert_called_once_with("A", "1", "/reset")

    def test_image_uses_album_admission(self):
        data = event()
        data["event_name"] = "message.image.received"
        data["message"].update({"caption": "máy nào?", "photo_url": "https://res.cloudinary.com/a.jpg",
                                "album_id": "album-1"})
        self.assertEqual(self.post(data).status_code, 200)
        self.store.enqueue_image.assert_called_once_with(
            "A", "1", "[Ảnh người dùng gửi] máy nào?", "https://res.cloudinary.com/a.jpg", "album-1",
        )
        self.store.enqueue.assert_not_called()

    def test_queue_errors_return_503_without_exposing_details(self):
        for error, detail in ((QueueFull(), "ANT queue busy"),
                              (RuntimeError("private database connection string"), "ANT not ready")):
            with self.subTest(error=type(error).__name__):
                self.store.enqueue.side_effect = error
                response = self.post(event())
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), {"detail": detail})
        self.worker.wake.set.assert_not_called()

    def test_ready_rejects_unavailable_worker_or_database(self):
        self.worker.thread.is_alive.return_value = False
        self.assertEqual(self.client.get("/ready").status_code, 503)
        self.worker.thread.is_alive.return_value = True
        self.worker.last_heartbeat = time.monotonic() - 241
        self.assertEqual(self.client.get("/ready").status_code, 503)
        self.worker.last_heartbeat = time.monotonic()
        self.store.ping.side_effect = RuntimeError("private database details")
        response = self.client.get("/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "ANT not ready"})
