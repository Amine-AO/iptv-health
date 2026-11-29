import gzip
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from guide import build_guide, exact_mapping


class GuideTests(unittest.TestCase):
    def test_overlap_mapping_and_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "guide.xml.gz"
            with gzip.open(source, "wt") as xml:
                xml.write("""<tv>
                  <channel id="1"><display-name>Example News</display-name></channel>
                  <channel id="2"><display-name>Ambiguous</display-name></channel>
                  <channel id="3"><display-name>Ambiguous</display-name></channel>
                  <programme channel="1" start="20261129200000 +0100" stop="20261129220000 +0100"><title>On now</title></programme>
                  <programme channel="1" start="20261129200000 +0100" stop="20261129220000 +0100"><title>On now</title></programme>
                  <programme channel="1" start="20261129190000 +0000" stop="20261129200000 +0000"><title>Ended</title></programme>
                  <programme channel="1" start="20261130075900 +0000" stop="20261130090000 +0000"><title>Within window</title></programme>
                  <programme channel="1" start="20261130080000 +0000" stop="20261130090000 +0000"><title>Outside window</title></programme>
                  <programme channel="2" start="20261129200000 +0000" stop="20261129210000 +0000"><title>Unmapped</title></programme>
                </tv>""")
            mapping = exact_mapping(source, [
                {"id": "Example.us", "name": "EXAMPLE NEWS"},
                {"id": "Other.us", "name": "Ambiguous"},
            ])
            self.assertEqual(mapping, {"Example.us": "1"})
            now = datetime(2026, 11, 29, 20, tzinfo=timezone.utc)
            guide = build_guide(source, mapping, "US", now)
        self.assertEqual(set(guide["channels"]), {"Example.us"})
        self.assertEqual([row[2] for row in guide["channels"]["Example.us"]],
                         ["On now", "Within window"])
        self.assertEqual(guide["window_end"], "2026-11-30T08:00:00+00:00")

    def test_conditional_source_and_previous_published_file(self):
        from unittest.mock import patch
        from urllib.error import HTTPError

        from publish_guides import fetch_xml, refresh

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            cache = folder / "cache"
            cache.mkdir()
            feed = folder / "feed"
            feed.mkdir()
            previous = feed / "uk.json"
            previous.write_bytes(b"last successful guide")
            cached = cache / "UK.xml.gz"
            cached.touch()
            (cache / "UK.json").write_text('{"If-None-Match":"etag"}')
            unchanged = HTTPError("https://epg.pw/", 304, "Not Modified", {}, None)
            with patch("publish_guides.urlopen", side_effect=unchanged) as fetch:
                self.assertEqual(fetch_xml("UK", cache, folder), (cached, None))
                request = fetch.call_args.args[0]
                self.assertTrue(request.full_url.endswith("epg_GB.xml.gz"))
                self.assertEqual(request.get_header("If-none-match"), "etag")
            with patch("publish_guides.fetch_xml", side_effect=TimeoutError("test timeout")):
                self.assertEqual(refresh("UK", cache, feed, datetime.now(timezone.utc)),
                                 (False, False))
            self.assertEqual(previous.read_bytes(), b"last successful guide")

    def test_source_offset_is_applied_before_selecting_programmes(self):
        from publish_guides import SOURCE_TIMESTAMP_OFFSET

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "guide.xml"
            source.write_text("""<tv>
              <programme channel="1" start="20261130030000 +0000" stop="20261130031500 +0000"><title>Tagesschau</title></programme>
              <programme channel="1" start="20261130150500 +0000" stop="20261130152000 +0000"><title>Within the corrected window</title></programme>
            </tv>""")
            now = datetime(2026, 11, 29, 19, 10, tzinfo=timezone.utc)
            result = build_guide(
                source, {"DasErste.de": "1"}, "DE", now,
                timestamp_offset=SOURCE_TIMESTAMP_OFFSET,
            )
        entries = result["channels"]["DasErste.de"]
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0][:2], (
            int(datetime(2026, 11, 29, 19, 0, tzinfo=timezone.utc).timestamp()),
            int(datetime(2026, 11, 29, 19, 15, tzinfo=timezone.utc).timestamp()),
        ))
