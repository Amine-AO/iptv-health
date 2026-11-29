"""Refresh country guides while retaining the last successful country files."""

import argparse
import gzip
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from guide import build_guide, exact_mapping

COUNTRIES = tuple("AU BR CA CN DE FR HK ID IN JP MY NZ PH RU SG TW UK US VN ZA".split())
EPG_CODES = {"UK": "GB"}
# The country feeds encode UTC+08:00 wall times with a UTC offset label.
SOURCE_TIMESTAMP_OFFSET = timedelta(hours=-8)


def encode(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def fetch_xml(country, cache, staging):
    code = EPG_CODES.get(country, country)
    cached = cache / f"{country}.xml.gz"
    validators = cache / f"{country}.json"
    headers = json.loads(validators.read_text()) if cached.exists() and validators.exists() else {}
    url = f"https://epg.pw/xmltv/epg_{code}.xml.gz"
    try:
        with urlopen(Request(url, headers=headers), timeout=35) as response:
            fresh = {}
            for response_header, request_header in (
                ("ETag", "If-None-Match"), ("Last-Modified", "If-Modified-Since")
            ):
                if response.headers.get(response_header):
                    fresh[request_header] = response.headers[response_header]
            if headers and headers == fresh:
                return cached, None
            path = staging / cached.name
            with path.open("wb") as output:
                shutil.copyfileobj(response, output)
            return path, fresh
    except HTTPError as error:
        if error.code == 304 and cached.exists():
            return cached, None
        raise


def refresh(country, cache, feed, now):
    try:
        with TemporaryDirectory(dir=cache) as directory:
            temp = Path(directory)
            source, validators = fetch_xml(country, cache, temp)
            catalog_url = f"https://duckkota.github.io/iptv/api/v1/by-country/{country.lower()}.json"
            with urlopen(catalog_url, timeout=25) as response:
                catalog = json.load(response)
            mapping = exact_mapping(source, catalog)
            guide = build_guide(source, mapping, country, now, timestamp_offset=SOURCE_TIMESTAMP_OFFSET)
            payload = encode(guide)
            compressed = gzip.compress(payload, mtime=0)
            basename = country.lower() + ".json"
            # Stage both encodings before replacing any previously published file.
            with TemporaryDirectory(dir=feed) as output_dir:
                output = Path(output_dir)
                for name, data in ((basename, payload), (basename + ".gz", compressed)):
                    (output / name).write_bytes(data)
                for name in (basename, basename + ".gz"):
                    (output / name).replace(feed / name)
            if validators is not None:
                (temp / "validators").write_bytes(encode(validators))
                source.replace(cache / f"{country}.xml.gz")
                (temp / "validators").replace(cache / f"{country}.json")
            source_state = "cached XMLTV" if validators is None else "new XMLTV"
            print(f"{country}: {len(guide['channels'])} channels, "
                  f"{len(compressed):,} gzip bytes ({source_state})", flush=True)
            return True, validators is not None
    except Exception as error:
        print(f"{country}: refresh failed ({error})", flush=True)
        return False, False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--feed", required=True, type=Path)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--cache-changed", required=True, type=Path)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda country: refresh(country, args.cache, args.feed, now), COUNTRIES))
    if any(changed for _, changed in results):
        args.cache_changed.touch()
    if not any(success for success, _ in results):
        raise SystemExit("No country could be refreshed; the existing feed was preserved")
    available = {}
    for country in COUNTRIES:
        path = args.feed / f"{country.lower()}.json"
        if path.exists():
            guide = json.loads(path.read_text())
            available[country] = {
                "json": path.name,
                "gzip": path.name + ".gz",
                "generated_at": guide["generated_at"],
                "window_end": guide["window_end"],
                "channels": len(guide["channels"]),
            }
    (args.feed / "index.json").write_bytes(encode({
        "schema_version": 1,
        "generated_at": now.isoformat(timespec="seconds"),
        "countries": available,
        "refresh_failed": [country for country, (success, _) in zip(COUNTRIES, results) if not success],
    }))


if __name__ == "__main__":
    main()
