import base64
from dataclasses import replace
import io
import json
import os
import unittest
from unittest.mock import MagicMock, Mock, patch

from fastapi.testclient import TestClient
from PIL import Image

from app import main
from app.core import lifespan as app_lifespan
from app.modules.webhook import service as webhook_service
from app.integrations.image_hosts import is_allowed_image_host, parse_image_hosts
from app.common.exceptions import MediaError
from app.integrations.media import download_image
from app.modules.ai.legacy_service import OpenRouter
from app.core.config import Settings


TEST_ENV = {
    "ADMIN_ID": "A", "GROUP_ID": "G", "BOT_NAME": "ANT",
    "ZALO_BOT_TOKEN": "test-token", "ZALO_WEBHOOK_SECRET": "test-secret",
    "DATABASE_URL": "postgresql://test", "OPENROUTER_API_KEY": "test-key",
    "ANT_ALLOWED_IMAGE_HOSTS": "res.cloudinary.com,*.zdn.vn",
}
PHOTO_URL = "https://photo-stal-36.zdn.vn/image.png?token=private"


def settings():
    with patch.dict(os.environ, TEST_ENV, clear=True):
        return Settings.load()


def image_bytes(format_="PNG"):
    data = io.BytesIO()
    Image.new("RGB", (4, 3), "red").save(data, format=format_)
    return data.getvalue()


class ImageHostTests(unittest.TestCase):
    def test_wildcard_and_exact_hosts(self):
        hosts = parse_image_hosts(" Res.Cloudinary.COM, *.ZDN.VN, ,")
        self.assertEqual(hosts, ("res.cloudinary.com", "*.zdn.vn"))
        for host in ("photo-stal-36.zdn.vn", "a.zdn.vn", "a.b.zdn.vn",
                     "PHOTO-STAL-36.ZDN.VN", "res.cloudinary.com"):
            with self.subTest(host=host):
                self.assertTrue(is_allowed_image_host(host, hosts))
        for host in ("zdn.vn", "fakezdn.vn", "photo.fakezdn.vn", "zdn.vn.example.com",
                     "photo.zdn.vn.example.com", "res.cloudinary.com.example.com",
                     "sub.res.cloudinary.com", "evil-zdn.vn", ".zdn.vn", "a..zdn.vn",
                     "-a.zdn.vn", "a-.zdn.vn", "a_b.zdn.vn", "*.zdn.vn",
                     "a.zdn.vn.", "a.zdn.vn/path", "a.zdn.vn:443", "á.zdn.vn",
                     "a" * 64 + ".zdn.vn", ".".join(["a" * 63] * 4) + ".zdn.vn", None):
            with self.subTest(host=host):
                self.assertFalse(is_allowed_image_host(host, hosts))

    def test_apex_requires_explicit_entry_and_empty_list_denies(self):
        self.assertTrue(is_allowed_image_host("zdn.vn", ("zdn.vn",)))
        self.assertFalse(is_allowed_image_host("a.zdn.vn", ()))
        self.assertEqual(parse_image_hosts(" , "), ())

    def test_settings_load_with_wildcard(self):
        cfg = settings()
        self.assertEqual(cfg.image_hosts, ("res.cloudinary.com", "*.zdn.vn"))
        self.assertTrue(cfg.vision_enabled)
        self.assertTrue(cfg.search_enabled)
        self.assertEqual(cfg.database, "postgresql://test")

    def test_invalid_patterns_rejected_at_startup(self):
        for pattern in ("*", "*zdn.vn", "photo-*.zdn.vn", "*.*.zdn.vn", "*.vn",
                        "https://zdn.vn", "zdn.vn:443", "*.zdn.vn/path", "*.zdn.vn.",
                        "*.zdn..vn", "*.-zdn.vn", "a_b.zdn.vn", "a" * 64 + ".vn"):
            with self.subTest(pattern=pattern), patch.dict(os.environ, {
                    **TEST_ENV, "ANT_ALLOWED_IMAGE_HOSTS": pattern}, clear=True):
                with self.assertRaisesRegex(ValueError, "Invalid image host allowlist"):
                    Settings.load()

    def test_fastapi_startup_accepts_wildcard(self):
        store, worker = Mock(), Mock()
        with (patch.dict(os.environ, TEST_ENV, clear=True),
              patch.object(app_lifespan, "Store", return_value=store),
              patch.object(app_lifespan, "GWAIChat"),
              patch.object(app_lifespan, "Worker", return_value=worker),
              TestClient(main.app) as client):
            self.assertEqual(client.get("/").status_code, 200)
            self.assertEqual(main.app.state.cfg.image_hosts, settings().image_hosts)
            store.init.assert_called_once()
            worker.thread.start.assert_called_once()
        worker.thread.join.assert_called_once_with(5)

    def test_webhook_uses_same_allowlist_and_logs_only_untrusted_host(self):
        data = {"event_name": "message.image.received", "message": {
            "message_id": "1", "from": {"id": "A"},
            "chat": {"id": "A", "chat_type": "PRIVATE"}, "photo_url": PHOTO_URL}}
        with patch.object(webhook_service, "LOG") as log:
            self.assertEqual(webhook_service.extract(settings(), data)[3], PHOTO_URL)
            self.assertIsNone(webhook_service.extract(settings(), data)[4])
            log.info.assert_not_called()
            data["message"]["photo_url"] = "https://zdn.vn.example.com/image?token=private"
            # Untrusted URLs retain the existing worker error/notification path.
            self.assertIsNotNone(webhook_service.extract(settings(), data))
            log.info.assert_called_once_with(
                "ANT image webhook host=%s (not allowlisted)", "zdn.vn.example.com")


class ImageDownloadTests(unittest.TestCase):
    def setUp(self):
        self.cfg = replace(settings(), image_max_mb=1)
        self.session = MagicMock()
        self.response = self.session.get.return_value.__enter__.return_value
        self.response.status_code = 200
        self.response.headers = {}
        self.response.iter_content.return_value = [image_bytes()]
        dns_patch = patch("app.integrations.media.socket.getaddrinfo", return_value=[
            (None, None, None, None, ("93.184.216.34", 443))])
        self.dns = dns_patch.start()
        self.addCleanup(dns_patch.stop)

    def assert_media_error(self, code, url=PHOTO_URL):
        with self.assertRaises(MediaError) as raised:
            download_image(url, self.cfg, self.session)
        self.assertEqual(str(raised.exception), code)

    def test_zalo_download_converts_to_jpeg_without_redirects_or_env_auth(self):
        result = download_image(PHOTO_URL, self.cfg, self.session)
        self.assertTrue(result.startswith("data:image/jpeg;base64,"))
        with Image.open(io.BytesIO(base64.b64decode(result.split(",", 1)[1]))) as image:
            self.assertEqual((image.format, image.mode, image.size), ("JPEG", "RGB", (4, 3)))
        self.dns.assert_called_once()
        self.assertEqual(self.dns.call_args.args[:2], ("photo-stal-36.zdn.vn", 443))
        self.assertFalse(self.session.trust_env)
        self.session.get.assert_called_once_with(
            PHOTO_URL, stream=True, timeout=(5, 20), allow_redirects=False,
            headers={"Accept": "image/jpeg,image/png,image/webp"})

    def test_vision_receives_downloaded_zalo_image_as_data_url(self):
        api_session = Mock()
        api_session.post.return_value.status_code = 200
        api_session.post.return_value.json.return_value = {
            "id": "gen-test", "model": self.cfg.model,
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                "brand": "Redmi", "model": "K70E", "color": "red",
                "ram_gb": None, "storage_gb": None, "possible_models": ["K70E"],
                "evidence": ["logo"], "requires_verification": False})}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "cost": 0.001}}
        with patch("app.integrations.media.requests.Session", return_value=self.session):
            answer = OpenRouter(self.cfg, api_session).chat([], "K70E", photo_url=PHOTO_URL)
        self.assertIn("K70E", answer.text)
        api_session.post.assert_called_once()
        body = api_session.post.call_args.kwargs["json"]
        image_url = body["messages"][-1]["content"][1]["image_url"]["url"]
        self.assertTrue(image_url.startswith("data:image/jpeg;base64,"))
        self.assertNotIn(PHOTO_URL, json.dumps(body))
        self.session.close.assert_called_once()

    def test_spoofed_and_invalid_hosts_rejected_before_dns_or_http(self):
        for host in ("fakezdn.vn", "zdn.vn.example.com", "photo.zdn.vn.example.com",
                     "zdn.vn", "a..zdn.vn", "-a.zdn.vn", "a_b.zdn.vn"):
            with self.subTest(host=host):
                self.assert_media_error("image_host", "https://" + host + "/image.png")
        self.dns.assert_not_called()
        self.session.get.assert_not_called()

    def test_https_url_rules_still_enforced_for_wildcard(self):
        for url in ("http://photo.zdn.vn/image", "https://user:pass@photo.zdn.vn/image",
                    "https://photo.zdn.vn:8443/image", "https://photo.zdn.vn/image#fragment",
                    "https://photo.zdn.vn/image\n", "https://photo.zdn.vn/" + "a" * 4096):
            with self.subTest(url=url[:80]):
                self.assert_media_error("image_url", url)
        self.dns.assert_not_called()
        self.session.get.assert_not_called()

    def test_nonpublic_or_empty_dns_rejected(self):
        for addresses in ([], ["127.0.0.1"], ["10.0.0.1"], ["169.254.169.254"],
                          ["::1"], ["fc00::1"], ["93.184.216.34", "192.168.1.1"]):
            with self.subTest(addresses=addresses):
                self.dns.return_value = [(None, None, None, None, (ip, 443)) for ip in addresses]
                self.assert_media_error("image_host")
        self.session.get.assert_not_called()

    def test_dns_failure_rejected(self):
        self.dns.side_effect = OSError("DNS unavailable")
        self.assert_media_error("image_host")
        self.session.get.assert_not_called()

    def test_redirects_rejected_even_to_allowed_hosts(self):
        self.response.headers = {"Location": "https://another.zdn.vn/image.png"}
        for status in (301, 302, 307, 308):
            with self.subTest(status=status):
                self.response.status_code = status
                self.assert_media_error("image_download")
        self.assertEqual(self.session.get.call_count, 4)
        self.response.iter_content.assert_not_called()

    def test_declared_size_limit(self):
        self.response.headers = {"Content-Length": str(1024 * 1024 + 1)}
        self.assert_media_error("image_size")
        self.response.iter_content.assert_not_called()

    def test_streamed_size_limit(self):
        self.response.iter_content.return_value = [b"a" * (1024 * 1024), b"b"]
        self.assert_media_error("image_size")

    def test_unsupported_and_invalid_image_formats(self):
        self.response.iter_content.return_value = [image_bytes("GIF")]
        self.assert_media_error("image_format")
        self.response.iter_content.return_value = [b"not an image"]
        self.assert_media_error("image_download")

    def test_pixel_limit(self):
        with patch("app.integrations.media.Image.open") as open_image:
            image = open_image.return_value.__enter__.return_value
            image.format, image.width, image.height = "PNG", 6000, 4001
            self.assert_media_error("image_format")
            image.load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
