import io
import shutil
import unittest
import wave
from unittest.mock import AsyncMock, patch

from media_probe import detect_media, hls_target, probe_media


class MediaTests(unittest.IsolatedAsyncioTestCase):
    def test_hls_targets(self):
        self.assertEqual(
            hls_target(b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=50000\nvideo.m3u8\n"),
            ("variant", "video.m3u8"),
        )
        self.assertEqual(
            hls_target(b"#EXTM3U\n#EXTINF:6,\nolder.ts\n#EXTINF:6,\nlatest.ts\n"),
            ("segment", "older.ts"),
        )
        self.assertEqual(
            hls_target(b"#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"key\"\nvideo.ts\n"),
            ("unsupported", None),
        )

    async def test_manifest_success_does_not_mask_segment_denial(self):
        with patch("media_probe.fetch_prefix", new_callable=AsyncMock) as fetch:
            fetch.side_effect = [
                ("reachable", 200, b"#EXTM3U\n#EXTINF:6,\nsegment.ts\n", "https://example.org/hls/index"),
                ("blocked", 403, b"", "https://example.org/hls/segment.ts"),
            ]
            status = await probe_media(None, ("https://example.org/index", "", ""), None)
            self.assertEqual(status, "blocked")
            self.assertEqual(fetch.await_args.args[1][0], "https://example.org/hls/segment.ts")

    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe unavailable")
    async def test_ffprobe_distinguishes_media_from_http_text(self):
        sample = io.BytesIO()
        with wave.open(sample, "wb") as output:
            output.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            output.writeframes(bytes(16000))
        self.assertEqual(await detect_media(sample.getvalue()), "media_detected")
        self.assertEqual(await detect_media(b"<html>unavailable</html>"), "media_unconfirmed")
