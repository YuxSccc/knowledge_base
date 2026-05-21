from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_kb.app import KnowledgeBaseApp
from personal_kb.youtube import _parse_vtt_segments, is_youtube_video_url


class YouTubeTests(unittest.TestCase):
    def test_detects_supported_video_urls(self) -> None:
        self.assertTrue(is_youtube_video_url("https://www.youtube.com/watch?v=ajhTv8seHuw"))
        self.assertTrue(is_youtube_video_url("https://youtu.be/ajhTv8seHuw"))
        self.assertTrue(is_youtube_video_url("https://www.youtube.com/shorts/abc123"))
        self.assertFalse(is_youtube_video_url("https://www.youtube.com/@channel"))
        self.assertFalse(is_youtube_video_url("https://example.com/watch?v=ajhTv8seHuw"))

    def test_parses_vtt_segments(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "caption.zh-Hans.vtt"
            path.write_text(
                """WEBVTT

00:00:01.000 --> 00:00:03.000
第一句话

00:00:03.500 --> 00:00:05.000
<c>第二句话</c>
""",
                encoding="utf-8",
            )

            segments = _parse_vtt_segments(path)

        self.assertEqual([row["text"] for row in segments], ["第一句话", "第二句话"])
        self.assertEqual(segments[0]["start"], 1.0)
        self.assertEqual(segments[1]["end"], 5.0)

    def test_app_routes_youtube_url(self) -> None:
        with TemporaryDirectory() as temp:
            app = KnowledgeBaseApp(Path(temp))
            try:
                with patch.object(app.youtube, "add", return_value=[{"status": "ok"}]) as add_mock:
                    result = app.add("https://www.youtube.com/watch?v=ajhTv8seHuw")
            finally:
                app.db.close()

        self.assertEqual(result, [{"status": "ok"}])
        add_mock.assert_called_once_with("https://www.youtube.com/watch?v=ajhTv8seHuw")

    def test_inspect_uses_yt_dlp_metadata(self) -> None:
        class FakeYoutubeDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def extract_info(self, url, download=False):
                return {
                    "id": "abc123",
                    "title": "测试视频",
                    "uploader": "作者",
                    "channel_id": "channel-1",
                    "channel_url": "https://www.youtube.com/@author",
                    "duration": 12,
                    "upload_date": "20260521",
                    "webpage_url": url,
                }

        fake_module = types.SimpleNamespace(YoutubeDL=FakeYoutubeDL, version=types.SimpleNamespace(__version__="test"))
        with TemporaryDirectory() as temp:
            app = KnowledgeBaseApp(Path(temp))
            try:
                with patch("personal_kb.youtube._load_yt_dlp", return_value=fake_module):
                    inspection = app.youtube.inspect("https://youtu.be/abc123")
            finally:
                app.db.close()

        self.assertEqual(inspection.video_id, "abc123")
        self.assertEqual(inspection.title, "测试视频")
        self.assertEqual(inspection.creator_name, "作者")
        self.assertEqual(inspection.published_at_iso, "2026-05-21T00:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
