"""Project-level deployment wiring that no single app owns."""

import importlib
import tempfile
from pathlib import Path

from django.test import SimpleTestCase, override_settings
from django.urls import clear_url_caches

import SkillSwap.urls


class ProductionMediaTests(SimpleTestCase):
    """Uploads (avatars, banners) must still load when DEBUG is off."""

    def setUp(self):
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        (Path(self.media.name) / "profiles").mkdir()
        (Path(self.media.name) / "profiles" / "avatar.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        self.addCleanup(self.reload_urls)

    def reload_urls(self):
        # urls.py decides its media route at import time.
        clear_url_caches()
        importlib.reload(SkillSwap.urls)

    def get(self, path, *, serve_media):
        with override_settings(DEBUG=False, MEDIA_ROOT=self.media.name,
                               SKILLSWAP_SERVE_MEDIA=serve_media,
                               SECURE_SSL_REDIRECT=False):
            self.reload_urls()
            return self.client.get(path)

    def test_uploads_are_served_with_nosniff(self):
        response = self.get("/media/profiles/avatar.png", serve_media=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

    def test_route_is_absent_when_turned_off(self):
        self.assertEqual(self.get("/media/profiles/avatar.png", serve_media=False).status_code, 404)

    def test_paths_outside_media_root_are_refused(self):
        for path in ("/media/../manage.py", "/media/%2e%2e/manage.py", "/media//etc/passwd"):
            with self.subTest(path=path):
                response = self.get(path, serve_media=True)
                # 400 (SuspiciousFileOperation) or 404, never the file.
                self.assertIn(response.status_code, (400, 404))
                self.assertNotIn(b"django", b"".join(getattr(response, "streaming_content", [response.content])))
