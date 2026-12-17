import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ai_power_social_news_platform import demo_export


class FakeResponse:
    def __init__(self, status: int, body: object = None, content: bytes = b"", mime: str = "application/json"):
        self.status_code, self._body, self.content = status, body, content
        self.headers = {"content-type": mime}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeClient:
    """Answers the routes the exporter reads; counts file downloads."""

    def __init__(self, routes: dict[str, object]):
        self.routes, self.downloads = routes, 0

    def get(self, path: str) -> FakeResponse:
        if path.endswith("/file") or "/video/" in path:
            self.downloads += 1
            mime = "video/mp4" if "/video/" in path else "image/png"
            return FakeResponse(200, content=b"bytes", mime=mime)
        route = path.removeprefix("/api/")
        return FakeResponse(200, self.routes[route]) if route in self.routes else FakeResponse(404)


def fake_ffmpeg(_ffmpeg, src: Path, dst: Path, video: bool, rendered: bool = False) -> None:
    shutil.copyfile(src, dst)


@mock.patch.object(demo_export, "_ffmpeg", fake_ffmpeg)
class DemoExportTests(unittest.TestCase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.out, True)

    def routes(self, **extra) -> dict[str, object]:
        routes = {r: {} for r in demo_export.GLOBAL_ROUTES}
        routes["board"] = [{"id": 1, "title": "T", "status": "published"}]
        routes["stories/1"] = {"id": 1, "title": "T"}
        routes["stories/1/assets"] = {"items": [{"id": 5, "file_url": "/api/assets/5/file"},
                                                {"id": 6, "file_url": "/api/assets/5/file"}]}
        routes["stories/1/studio"] = {"video": {"file_url": "/api/stories/1/video/9"}}
        routes.update(extra)
        return routes

    def read(self, route: str):
        return json.loads((self.out / "data" / f"{route}.json").read_text(encoding="utf-8"))

    def test_routes_are_written_at_their_path_with_links_to_local_copies(self):
        client = FakeClient(self.routes())
        demo_export.Exporter(client, self.out, "ffmpeg").run()
        items = self.read("stories/1/assets")["items"]
        self.assertEqual(items[0]["file_url"], "/demo/media/assets-5-file.webp")
        self.assertEqual(items[1]["file_url"], items[0]["file_url"])
        self.assertEqual(client.downloads, 2)   # the shared asset once, the video once
        self.assertEqual(self.read("stories/1/studio")["video"]["file_url"], "/demo/media/stories-1-video-9.mp4")
        self.assertTrue((self.out / "media" / "stories-1-video-9.mp4").is_file())
        self.assertFalse((self.out / "data" / "stories/1/posts.json").exists())   # 404 routes are skipped
        self.assertEqual(self.read("meta")["stories"], [1])

    def test_a_local_path_or_key_is_never_written(self):
        for leak in ("C:\\Users\\someone\\state\\a.png", "AIza" + "x" * 30, "postgresql://u:p@localhost/db"):
            client = FakeClient(self.routes(**{"stories/1": {"note": leak}}))
            with self.subTest(leak=leak[:10]), self.assertRaises(SystemExit):
                demo_export.Exporter(client, self.out, "ffmpeg").run()


if __name__ == "__main__":
    unittest.main()
