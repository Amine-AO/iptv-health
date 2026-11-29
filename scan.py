import argparse
import asyncio
import hashlib
import ipaddress
import itertools
import json
import re
import socket
from time import monotonic
from collections import Counter, defaultdict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver
from yarl import URL

SOURCE = "https://duckkota.github.io/iptv/api/v1/channels.json"
OUTPUT = Path("public")
HEALTH_FEED = "https://amine-ao.github.io/iptv-health/health.json"


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def request_for(stream):
    return tuple(stream.get(field) or "" for field in ("url", "referrer", "user_agent"))


def request_id(request):
    encoded = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def public_ip(value):
    address = ipaddress.ip_address(value)
    return address.is_global and not address.is_multicast


class PublicResolver(AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
        records = await asyncio.get_running_loop().getaddrinfo(
            host, port, family=family, type=socket.SOCK_STREAM
        )
        public_records = [
            {"hostname": host, "host": address[0], "port": address[1],
             "family": kind, "proto": proto, "flags": socket.AI_NUMERICHOST}
            for kind, _, proto, _, address in records
            if public_ip(address[0])
        ]
        if not public_records:
            raise OSError("Host has no public address")
        return public_records

    async def close(self):
        pass


def allowed_url(url):
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if parsed.scheme not in {"http", "https"} or not host or parsed.username is not None:
            return False
        # aiohttp handles IP literals without consulting the DNS resolver.
        try:
            return public_ip(host)
        except ValueError:
            return True
    except ValueError:
        return False


async def probe(session, request, slots):
    status, code, _, _ = await fetch_prefix(session, request, slots, 1, 1024)
    return status, code


async def fetch_prefix(session, request, slots, size, range_size):
    url, referrer, agent = request
    if not allowed_url(url):
        return "unsupported", None, b"", url
    headers = {"Range": f"bytes=0-{range_size - 1}", "Accept-Encoding": "identity"}
    if referrer:
        headers["Referer"] = referrer
    if agent:
        headers["User-Agent"] = agent

    try:
        redirects = 0
        while True:
            host = (URL(url).raw_host or "").rstrip(".").lower()
            async with slots[host], asyncio.timeout(15):
                async with session.get(url, headers=headers, allow_redirects=False) as response:
                    code = response.status
                    if code in {301, 302, 303, 307, 308} and response.headers.get("Location"):
                        if redirects == 4:
                            return "redirect_limit", None, b"", url
                        redirects += 1
                        url = str(response.url.join(URL(response.headers["Location"])))
                        if not allowed_url(url):
                            return "unsupported", code, b"", url
                        headers.pop("Referer", None)
                        continue
                    if code in {400, 416} and "Range" in headers:
                        del headers["Range"]
                        continue
                    if code in {401, 403, 451}:
                        return "blocked", code, b"", url
                    if code == 429:
                        return "rate_limited", code, b"", url
                    if code in {404, 410}:
                        return "missing", code, b"", url
                    if code in {200, 206}:
                        data = bytearray()
                        while len(data) < size:
                            chunk = await response.content.read(size - len(data))
                            if not chunk:
                                break
                            data.extend(chunk)
                        if data:
                            return "reachable", code, bytes(data), str(response.url)
                    return "error", code, b"", url
    except TimeoutError:
        return "timeout", None, b"", url
    except (aiohttp.ClientError, OSError, ValueError):
        return "error", None, b"", url


async def scan(channels):
    requests = dict.fromkeys(
        request_for(stream) for channel in channels for stream in channel["streams"]
    )
    # Interleave hosts so large providers cannot fill the whole work queue.
    buckets = defaultdict(list)
    for request in requests:
        try:
            host = urlsplit(request[0]).hostname
        except ValueError:
            host = None
        buckets[host].append(request)
    pending = iter(
        request for row in itertools.zip_longest(*buckets.values())
        for request in row if request is not None
    ) if buckets else iter(())
    results = {}
    slots = defaultdict(lambda: asyncio.Semaphore(4))
    # Workers and host slots bound concurrency before the network deadline starts.
    connector = aiohttp.TCPConnector(limit=0, resolver=PublicResolver())
    async with aiohttp.ClientSession(
        connector=connector,
        cookie_jar=aiohttp.DummyCookieJar(),
        auto_decompress=False,
        timeout=aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=7),
    ) as session:
        async def worker():
            for request in pending:
                status, code = await probe(session, request, slots)
                results[request] = {
                    "status": status, "http_status": code, "checked_at": timestamp()
                }

        await asyncio.gather(*(worker() for _ in range(96)))
    return results


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")


def update_history(result, prior):
    status = result["status"]
    if status == "reachable":
        return {"last_reachable_at": result["checked_at"], "consecutive_failures": 0}
    failures = prior.get("consecutive_failures", 0)
    if status in {"missing", "error", "timeout"}:
        failures += 1
    return {
        "last_reachable_at": prior.get("last_reachable_at"),
        "consecutive_failures": failures,
    }


async def load_history(session):
    url = urljoin(HEALTH_FEED, "history.json")
    async with session.get(url, headers={"Cache-Control": "no-cache"}, allow_redirects=False) as response:
        if response.status == 404:
            return {}
        response.raise_for_status()
        return (await response.json())["streams"]


def publish(channels, results, started, source_catalog=None, previous_history=None):
    previous_history = previous_history or {}
    ids = {request: request_id(request) for request in results}
    history = {
        ids[request]: update_history(result, previous_history.get(ids[request], {}))
        for request, result in results.items()
    }
    countries = defaultdict(dict)
    for channel in channels:
        country = (channel.get("country") or "").lower()
        if not re.fullmatch("[a-z]{2}", country):
            country = "unknown"
        streams = [request_for(stream) for stream in channel["streams"]]
        countries[country][channel["id"]] = {
            "status": (
                "no_stream" if not streams else
                "reachable" if any(results[request]["status"] == "reachable" for request in streams)
                else "unconfirmed"
            ),
            "streams": [
                {"url": request[0], "id": ids[request], **results[request], **history[ids[request]]}
                for request in streams
            ],
        }

    finished = timestamp()
    paths = {}
    for country, entries in sorted(countries.items()):
        paths[country] = f"by-country/{country}.json"
        write_json(OUTPUT / paths[country], {"generated_at": finished, "channels": entries})

    write_json(OUTPUT / "history.json", {"generated_at": finished, "streams": history})
    write_json(OUTPUT / "health.json", {
        "schema_version": 1,
        "source": SOURCE,
        "source_catalog": source_catalog,
        "probe": "http_response_with_body",
        "started_at": started,
        "generated_at": finished,
        "channel_count": len(channels),
        "stream_count": sum(len(channel["streams"]) for channel in channels),
        "unique_request_count": len(results),
        "statuses": dict(Counter(result["status"] for result in results.values())),
        "countries": paths,
    })
    print(f"Published {len(channels):,} channels and {len(results):,} unique probes")


def catalog_version(headers):
    return {
        "etag": headers["ETag"].removeprefix("W/"),
        "published_at": parsedate_to_datetime(headers["Last-Modified"]).isoformat(),
    }


def should_scan(version, previous, now):
    published = datetime.fromisoformat(version["published_at"])
    covered = previous.get("source_catalog") or {}
    if covered.get("etag", "").removeprefix("W/") == version["etag"]:
        return False
    if covered and published < datetime.fromisoformat(covered["published_at"]):
        return False
    if not covered and previous.get("started_at"):
        if published <= datetime.fromisoformat(previous["started_at"]):
            return False
    return (now - published).total_seconds() >= 300


async def load_catalog(session, refresh_only):
    headers = {"Cache-Control": "no-cache", "Accept-Encoding": "identity"}
    if not refresh_only:
        async with session.get(SOURCE, headers=headers, allow_redirects=False) as response:
            response.raise_for_status()
            return await response.json(), catalog_version(response.headers)

    async with session.get(HEALTH_FEED, headers=headers, allow_redirects=False) as response:
        if response.status == 404:
            previous = {}
        else:
            response.raise_for_status()
            previous = await response.json()

    deadline = monotonic() + 15 * 60
    while monotonic() < deadline:
        async with session.head(SOURCE, headers=headers, allow_redirects=False) as response:
            response.raise_for_status()
            version = catalog_version(response.headers)
        if should_scan(version, previous, datetime.now(timezone.utc)):
            async with session.get(SOURCE, headers=headers, allow_redirects=False) as response:
                response.raise_for_status()
                downloaded = catalog_version(response.headers)
                if downloaded == version:
                    return await response.json(), downloaded
        await asyncio.sleep(60)
    return None


async def main(refresh_only):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
        catalog = await load_catalog(session, refresh_only)
        if catalog is None:
            print("No new catalog ready during the refresh window")
            return
        previous_history = await load_history(session)
    channels, source_catalog = catalog
    if not isinstance(channels, list) or not channels or not any(c["streams"] for c in channels):
        raise ValueError("The upstream catalog has no streams")
    started = timestamp()
    start = monotonic()
    results = await scan(channels)
    scan_seconds = monotonic() - start
    publish(channels, results, started, source_catalog, previous_history)
    size = sum(path.stat().st_size for path in OUTPUT.rglob("*.json"))
    print(f"Probe time: {scan_seconds:.1f}s; snapshot size: {size:,} bytes")
    print("Probe outcomes:", dict(Counter(result["status"] for result in results.values())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh-only", action="store_true")
    asyncio.run(main(parser.parse_args().refresh_only))
