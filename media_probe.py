"""Bounded HTTP media checks. ffprobe analyses local bytes only."""

import argparse
import asyncio
import json
import shutil
from collections import Counter, defaultdict
from time import monotonic

import aiohttp
from yarl import URL

from scan import PublicResolver, fetch_prefix, load_catalog, request_for

SAMPLE_SIZE = 256 * 1024
MANIFEST_LIMIT = 3


def hls_target(data):
    lines = data.decode("utf-8-sig", errors="replace").splitlines()
    if not lines or lines[0].strip() != "#EXTM3U":
        return None
    if any(line.startswith(("#EXT-X-BYTERANGE", "#EXT-X-MAP", "#EXT-X-KEY")) for line in lines):
        return "unsupported", None
    variant = False
    segments = []
    for line in lines[1:]:
        line = line.strip()
        if line.startswith("#EXT-X-STREAM-INF:"):
            variant = True
        elif line and not line.startswith("#"):
            if variant:
                return "variant", line
            segments.append(line)
    # Prefer a completed segment behind the live edge.
    return ("segment", segments[max(0, len(segments) - 2)]) if segments else ("unsupported", None)


async def detect_media(data):
    process = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-protocol_whitelist", "pipe",
        "-format_whitelist", "mpegts,mov,matroska,webm,ogg,mp3,aac,flac,wav,flv",
        "-probesize", str(SAMPLE_SIZE), "-show_entries", "stream=codec_type,codec_name",
        "-of", "json", "-i", "pipe:0", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(5):
            output, _ = await process.communicate(data)
    except TimeoutError:
        return "timeout"
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
    if process.returncode:
        return "media_unconfirmed"
    streams = json.loads(output).get("streams", [])
    detected = any(
        stream.get("codec_type") in {"audio", "video"} and stream.get("codec_name")
        for stream in streams
    )
    return "media_detected" if detected else "media_unconfirmed"


async def probe_media(session, request, slots):
    url, referrer, agent = request
    for _ in range(MANIFEST_LIMIT):
        status, _, data, final_url = await fetch_prefix(
            session, (url, referrer, agent), slots, SAMPLE_SIZE, SAMPLE_SIZE
        )
        if status != "reachable":
            return status
        target = hls_target(data)
        if target is None:
            return await detect_media(data)
        kind, path = target
        if kind == "unsupported":
            return kind
        destination = URL(final_url).join(URL(path))
        if URL(url).origin() != destination.origin():
            referrer = ""
        url = str(destination)
        if kind == "segment":
            status, _, data, _ = await fetch_prefix(
                session, (url, referrer, agent), slots, SAMPLE_SIZE, SAMPLE_SIZE
            )
            return await detect_media(data) if status == "reachable" else status
    return "unsupported"


async def benchmark(limit, names):
    if not shutil.which("ffprobe"):
        raise RuntimeError("ffprobe is required")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
        channels, _ = await load_catalog(session, False)
    selected = {}
    named_requests = set()
    for channel in channels:
        named = any(name.casefold() in channel["name"].casefold() for name in names)
        if named:
            for stream in channel["streams"]:
                request = request_for(stream)
                selected[request] = channel["id"]
                named_requests.add(request)
    catalog = [(request_for(s), ch["id"]) for ch in channels for s in ch["streams"]]
    if limit:
        step = max(1, len(catalog) // limit)
        catalog = catalog[::step][:limit]
    for request, channel_id in catalog:
        selected.setdefault(request, channel_id)

    start = monotonic()
    counts = Counter()
    pending = iter(selected.items())
    slots = defaultdict(lambda: asyncio.Semaphore(4))
    connector = aiohttp.TCPConnector(resolver=PublicResolver(), limit=0)
    async with aiohttp.ClientSession(
        connector=connector, cookie_jar=aiohttp.DummyCookieJar(),
        timeout=aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=7),
        auto_decompress=False,
    ) as session:
        async def worker():
            for request, channel_id in pending:
                try:
                    status = await probe_media(session, request, slots)
                except (ValueError, OSError):
                    status = "error"
                counts[status] += 1
                if request in named_requests:
                    print(f"{channel_id}: {status}", flush=True)
        await asyncio.gather(*(worker() for _ in range(24)))
    print(json.dumps({"probes": len(selected), "seconds": round(monotonic() - start, 1),
                      "statuses": dict(counts)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=120, help="0 benchmarks the full catalog")
    parser.add_argument("--name", action="append", default=[])
    args = parser.parse_args()
    if args.limit < 0:
        parser.error("--limit must be non-negative")
    asyncio.run(benchmark(args.limit, args.name))
