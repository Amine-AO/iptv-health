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
