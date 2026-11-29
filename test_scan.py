import asyncio
from collections import defaultdict
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web

import scan


class SnapshotTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_requests_share_results(self):
        url = "https://example.com/live"
        catalog = [
            {"id": "one.de", "country": "DE", "streams": [{"url": url}]},
            {"id": "two.fr", "country": "FR", "streams": [
                {"url": url}, {"url": url, "referrer": "https://example.com/"}
            ]},
            {"id": "empty.de", "country": "DE", "streams": []},
        ]
        with patch.object(scan, "probe", new_callable=AsyncMock) as probe:
            probe.return_value = ("reachable", 200)
            results = await scan.scan(catalog)
        self.assertEqual(probe.await_count, 2)
        with tempfile.TemporaryDirectory() as folder, patch.object(scan, "OUTPUT", Path(folder)):
            scan.publish(catalog, results, scan.timestamp())
            manifest = json.loads((Path(folder) / "health.json").read_text())
            de = json.loads((Path(folder) / manifest["countries"]["de"]).read_text())
            fr = json.loads((Path(folder) / manifest["countries"]["fr"]).read_text())
        self.assertEqual(manifest["stream_count"], 3)
        self.assertEqual(manifest["unique_request_count"], 2)
        self.assertEqual(de["channels"]["empty.de"]["status"], "no_stream")
        self.assertEqual(de["channels"]["one.de"]["streams"][0], fr["channels"]["two.fr"]["streams"][0])
        self.assertNotEqual(fr["channels"]["two.fr"]["streams"][0]["id"],
                            fr["channels"]["two.fr"]["streams"][1]["id"])

    async def test_probe_outcomes(self):
        seen = []

        async def respond(request):
            seen.append((request.path, request.headers.get("Range")))
            if request.path == "/reject-range":
                return web.Response(status=416 if request.headers.get("Range") else 200, body=b"data")
            if request.path == "/redirect":
                raise web.HTTPFound("/200")
            code = int(request.path[1:])
            return web.Response(status=code, body=b"data")

        app = web.Application()
        app.router.add_get("/{path}", respond)
        server = web.AppRunner(app)
        await server.setup()
        self.addAsyncCleanup(server.cleanup)
        site = web.TCPSite(server, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{server.addresses[0][1]}"
        slots = defaultdict(lambda: asyncio.Semaphore(1))
        async with aiohttp.ClientSession() as session:
            self.assertEqual(await scan.probe(session, (base, "", ""), slots), ("unsupported", None))
            with patch.object(scan, "allowed_url", return_value=True):
                for path, expected in [
                    ("redirect", ("reachable", 200)), ("204", ("error", 204)),
                    ("403", ("blocked", 403)), ("404", ("missing", 404)),
                    ("429", ("rate_limited", 429)),
                ]:
                    with self.subTest(path=path):
                        self.assertEqual(await scan.probe(session, (f"{base}/{path}", "", ""), slots), expected)

                self.assertEqual(
                    await scan.probe(session, (f"{base}/reject-range", "", ""), slots),
                    ("reachable", 200),
                )
                self.assertEqual(seen[-2:], [
                    ("/reject-range", "bytes=0-1023"), ("/reject-range", None)
                ])
                self.assertEqual(sum(path == "/429" for path, _ in seen), 1)
                self.assertEqual(sum(path == "/403" for path, _ in seen), 1)

                deadline = asyncio.timeout
                started = asyncio.Event()

                def short_deadline(seconds):
                    started.set()
                    return deadline(1)

                with patch.object(scan.asyncio, "timeout", side_effect=short_deadline):
                    async with slots["127.0.0.1"]:
                        waiting = asyncio.create_task(scan.probe(session, (f"{base}/200", "", ""), slots))
                        await asyncio.sleep(0)
                        self.assertFalse(started.is_set())
                        self.assertFalse(waiting.done())
                    self.assertEqual(await waiting, ("reachable", 200))
                    self.assertTrue(started.is_set())

    async def test_resolver_rejects_loopback(self):
        with self.assertRaises(OSError):
            await scan.PublicResolver().resolve("localhost", 80)

    def test_refresh_requires_a_new_catalog_at_least_five_minutes_old(self):
        from datetime import datetime, timedelta

        version = scan.catalog_version({
            "ETag": '"new"',
            "Last-Modified": "Sun, 29 Nov 2026 18:19:14 GMT",
        })
        published = datetime.fromisoformat(version["published_at"])
        ready = published + timedelta(minutes=5)
        self.assertFalse(scan.should_scan(version, {}, ready - timedelta(seconds=1)))
        self.assertTrue(scan.should_scan(version, {}, ready))
        weak = {**version, "etag": 'W/"new"'}
        self.assertFalse(scan.should_scan(version, {"source_catalog": weak}, ready))
        self.assertFalse(scan.should_scan(version, {"started_at": ready.isoformat()}, ready))
        newer = {"etag": '"other"', "published_at": ready.isoformat()}
        self.assertFalse(scan.should_scan(version, {"source_catalog": newer}, ready))

    def test_history_preserves_success_and_excludes_inconclusive_checks(self):
        at = "2026-11-29T18:19:14+00:00"
        first = scan.update_history({"status": "reachable", "checked_at": at}, {})
        self.assertEqual(first, {"last_reachable_at": at, "consecutive_failures": 0})
        failed = scan.update_history({"status": "timeout"}, first)
        self.assertEqual(failed, {"last_reachable_at": at, "consecutive_failures": 1})
        for status in ("blocked", "rate_limited", "unsupported"):
            self.assertEqual(scan.update_history({"status": status}, failed), failed)
        recovered = scan.update_history({"status": "reachable", "checked_at": at}, failed)
        self.assertEqual(recovered, first)
