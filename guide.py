"""Convert a country XMLTV guide into a compact rolling schedule."""

import argparse
import gzip
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree



def xmltv_time(value):
    if value is None:
        return None
    try:
        return datetime.strptime(value.strip(), "%Y%m%d%H%M%S %z").astimezone(timezone.utc)
    except ValueError:
        return None


def nodes(source):
    events = iter(ElementTree.iterparse(source, events=("start", "end")))
    _, root = next(events)
    for event, node in events:
        if event == "end" and node.tag in {"channel", "programme"}:
            yield node
            root.remove(node)


def name_key(name):
    return " ".join(name.casefold().split())


def exact_mapping(source_path, catalog):
    catalog_names = defaultdict(set)
    for channel in catalog:
        for name in [channel["name"], *(channel.get("alt_names") or [])]:
            if name:
                catalog_names[name_key(name)].add(channel["id"])

    matches = defaultdict(set)
    with open_xml(source_path) as source:
        for channel in nodes(source):
            if channel.tag == "programme":
                break
            for label in channel.findall("display-name"):
                names = catalog_names.get(name_key(label.text or ""), set())
                if names:
                    matches[channel.attrib["id"]].update(names)

    reverse = defaultdict(set)
    for source_id, ids in matches.items():
        for channel_id in ids:
            reverse[channel_id].add(source_id)
    return {
        channel_id: next(iter(source_ids))
        for channel_id, source_ids in reverse.items()
        if len(source_ids) == 1 and len(matches[next(iter(source_ids))]) == 1
    }


def open_xml(path):
    return gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb")


def build_guide(source_path, mapping, country, now, *, timestamp_offset=timedelta()):
    until = now + timedelta(hours=12)
    source_ids = defaultdict(list)
    for channel_id, source_id in mapping.items():
        source_ids[source_id].append(channel_id)
    schedules = defaultdict(set)

    with open_xml(source_path) as source:
        for programme in nodes(source):
            if programme.tag != "programme":
                continue
            matches = source_ids.get(programme.get("channel"))
            if not matches:
                continue
            start = xmltv_time(programme.get("start"))
            stop = xmltv_time(programme.get("stop"))
            title = (programme.findtext("title") or "").strip()
            if start is None or stop is None or not title:
                continue
            start += timestamp_offset
            stop += timestamp_offset
            if stop <= max(now, start) or start >= until:
                continue
            event = (int(start.timestamp()), int(stop.timestamp()), title)
            for channel_id in matches:
                schedules[channel_id].add(event)

    if not schedules:
        raise ValueError("No mapped programmes overlap the guide window")
    return {
        "schema_version": 1,
        "country": country,
        "generated_at": now.isoformat(timespec="seconds"),
        "window_end": until.isoformat(timespec="seconds"),
        "channels": {channel_id: sorted(events) for channel_id, events in sorted(schedules.items())},
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--country", required=True)
    parser.add_argument("--xmltv", required=True, type=Path)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--mapping", type=Path, help="JSON mapping DuckKota channel IDs to XMLTV IDs")
    parser.add_argument("--exact-names", action="store_true", help="Pilot matching using unique exact names")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    country = args.country.upper()
    if len(country) != 2 or not country.isascii() or not country.isalpha():
        parser.error("--country must be a two-letter country code")
    if args.mapping is None and not args.exact_names:
        parser.error("provide --mapping or explicitly enable --exact-names")
    catalog = json.loads(args.catalog.read_text())
    catalog_ids = {entry["id"] for entry in catalog}
    mapping = exact_mapping(args.xmltv, catalog) if args.exact_names else {}
    if args.mapping is not None:
        explicit = json.loads(args.mapping.read_text())
        for channel_id, source_id in explicit.items():
            if channel_id not in catalog_ids:
                parser.error(f"unknown catalog channel ID: {channel_id}")
            if not isinstance(source_id, (str, int)) or isinstance(source_id, bool) or not str(source_id).strip():
                parser.error(f"invalid XMLTV ID for {channel_id}")
            mapping[channel_id] = str(source_id)
    guide = build_guide(args.xmltv, mapping, country, datetime.now(timezone.utc))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=args.output.parent, delete=False) as temporary:
        staged = Path(temporary.name)
    try:
        staged.write_text(json.dumps(guide, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        staged.replace(args.output)
    finally:
        staged.unlink(missing_ok=True)
    print(f"{country}: {len(guide['channels']):,} channels, "
          f"{sum(map(len, guide['channels'].values())):,} programmes, "
          f"{args.output.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
