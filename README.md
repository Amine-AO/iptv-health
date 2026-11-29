# IPTV Health

Hourly HTTP reachability checks for the full DuckKota IPTV catalog. This feed
uses the catalog's stream URLs, referrers and user agents. Guide data can be
fetched independently.

## Consume the feed

Start with the [public health index](https://amine-ao.github.io/iptv-health/health.json). It lists countries and their
relative JSON paths, the snapshot timestamp, coverage counts and probe outcomes.
Each country file maps DuckKota channel IDs to their stream records. Match an
entry by URL, or compute its stream ID when the same URL uses different headers.

The stream ID is the lowercase SHA-256 hex digest of a UTF-8 JSON array
`[url, referrer, user_agent]`. Use empty strings for missing values and compact
JSON with literal Unicode characters.

The scanner starts with a small HTTP range request. If a server replies with
HTTP 400 or 416, it retries once without the Range header and still closes the
response after reading one byte. Blocked and rate-limited responses are
recorded immediately. Up to four requests can run concurrently per hostname.
Each request, including redirects and the retry, starts its own 15-second
network deadline after acquiring a host slot.

A `reachable` result means the scanner received HTTP 200 or 206 and read a byte
from the response. Actual playback depends on the viewer's network and player.
Use `checked_at` to assess freshness, and keep playback fallback available.
A channel without a stream has status `no_stream`. The scan skips authenticated
URLs, unsupported URL schemes, and non-public addresses.

## Deploy

Use a public GitHub repository and choose **GitHub Actions** under
**Settings → Pages → Build and deployment**. Run **Scan and publish stream
health** manually for the first deployment. The workflow also runs at minute
7 of each hour. Only a successful scan is deployed.

For local runs, install `requirements.txt` with Python 3.12 and run
`python scan.py`. The generated snapshot is written to `public/`.

## Client integration

1. Fetch the DuckKota channel catalog and the health feed's `health.json`.
2. Resolve the entry in `countries` (for example `de`) against the feed URL.
3. Find the DuckKota channel ID in the country file's `channels` object.
4. Match each stream's URL, or use its stream ID to distinguish header variants.
5. Prefer a stream that recently played on the device, then fresh `reachable`
   streams, then the remaining catalog entries. If the feed is stale or
   unavailable, use the catalog order after any recent local success.
6. If the player fails to start or stalls, try the next candidate. Record
   successes only after playback actually starts, and keep this preference on
   the device for a short period, such as 15 minutes. If a previously successful
   stream fails, remove its preference and continue with the backups.

Country files carry the same `generated_at` as the index. If they differ while
a deployment is propagating, retry on the next refresh. All timestamps are UTC.
Your EPG source and channel mapping stay independent of this feed.

| Stream status | Meaning |
| --- | --- |
| `reachable` | HTTP 200 or 206 with at least one byte received |
| `blocked` | HTTP 401, 403 or 451 from the runner's network |
| `missing` | HTTP 404 or 410 |
| `rate_limited` | HTTP 429 |
| `timeout` | Connection, read, or per-request network deadline expired |
| `unsupported` | Address or URL scheme excluded by the scanner |
| `redirect_limit` | Too many redirects |
| `error` | Another HTTP, DNS, TLS, connection, or response error |

A channel is `reachable` if any stream is reachable, `no_stream` if it has no
URLs, and `unconfirmed` otherwise. Reachability from the runner may differ
from reachability at the viewer's location. The probe reads an HTTP response
and does not decode media or fetch HLS segments.

## Verification

Run `python -m unittest -v` after installing the dependencies. The tests cover
duplicate requests, header variants, country files, redirects, HTTP status
mapping, Range fallback, slot wait timing, and rejection of loopback destinations.

## Full-catalog benchmark

The [29 November 2026 benchmark run](https://github.com/Amine-AO/iptv-health/actions/runs/46305646485)
measured the original scanner before Range fallback and host-slot timing changes. It used one standard Linux runner with 96 workers and a connector limit of four
connections per endpoint. Results are from one catalog snapshot.

| Metric | Result |
| --- | ---: |
| Channels | 31,202 |
| Stream entries and unique probes | 16,335 each |
| HTTP reachable | 11,754 |
| HTTP rate limited | 26 |
| Probe duration | 4 minutes 36 seconds |
| Scan job duration | 4 minutes 48 seconds |
| Pages deploy job duration | 11 seconds |
| Uncompressed JSON size | 5,622,992 bytes |
| Country files verified over Pages | 231 |

The public index and every country file were fetched after deployment. Their
timestamps, channel totals, stream totals and outcome counts agreed. The
hourly schedule targets minute 52. GitHub may delay scheduled runs, so use
`generated_at` to assess freshness.

## Refresh schedules

All times below are UTC.

| Job | GitHub schedule | Backup trigger |
| --- | --- | --- |
| Stream health | Every hour at :52 | Every hour at :02, after the preceding :52 slot |
| DuckKota catalog refresh check | 00:20, 06:20, 12:20, 18:20 | 00:25, 06:25, 12:25, 18:25 |
| Programme guides | 02:32, 06:32, 10:32, 14:32, 18:32, 22:32 | 02:42, 06:42, 10:42, 14:42, 18:42, 22:42 |

The backup triggers check for a corresponding GitHub run before dispatching
the workflow. GitHub lists these dispatches as `workflow_dispatch`.
Use the health and guide indexes' `generated_at` timestamps to verify
publication. A catalog refresh check publishes only when a new catalog is ready.

## Catalog refresh alignment

Hourly health scans run at minute 52. Four additional checks start at
00:20, 06:20, 12:20 and 18:20 UTC, around DuckKota's documented deployment
windows. They check the public channel catalog once a minute for up to
15 minutes. A refresh scan starts when the catalog differs from the last
published health snapshot and its HTTP Last-Modified timestamp is at least
five minutes old. If no new catalog is ready, the check exits without
probing streams or deploying. The hourly scans also pick up off-schedule
catalog changes.

The health index's `source_catalog` object records the actual channel
response's HTTP `etag` and `published_at` timestamp. The index's
`generated_at` is the time the health scan finished. Scheduled runs and
Pages deployments can be delayed.

## Experimental media benchmark

The manual **Benchmark media detection** workflow tests a bounded sample of
streams plus channels matching Journy or History. Set the sample size to
`0` for a full-catalog timing run. It reports outcome counts in the Actions
log. This workflow does not publish a snapshot or affect scheduled scans.

The benchmark reads up to 256 KiB per response. For supported HLS playlists
it follows one variant and checks a recent segment, then runs `ffprobe` on
the downloaded bytes with network protocols disabled. It reports
`media_detected` only when an audio or video stream with a recognized codec is
found. It skips encrypted, byte-range, and initialization-map playlists.
Incomplete samples can leave valid streams unconfirmed. Detection measures
the runner's network and cannot establish playback on a viewer's device.

## Stream history

Country files expose `last_reachable_at` and `consecutive_failures` per
stream ID. A successful HTTP check resets the streak. Missing responses,
errors and timeouts increment it. Access blocks, rate limits and unsupported
checks leave the streak alone. The most recent observation is still available
in `status` and `checked_at`. History begins with the first deployment that
includes these fields. Use it as a ranking signal alongside recent playback
on the device.

The [first GitHub pilot](https://github.com/Amine-AO/iptv-health/actions/runs/46313011851)
checked 171 distinct streams in 15.6 seconds of probe time. It detected media
on 98 streams, including the checked `Journy.us` and `History.us` URLs.
Both channels had previously failed in a home-network playback sample.
This pilot measured runner-side media detection and did not reproduce those
playback failures. It does not establish an accuracy gain for home playback.

## Compact programme guides

The separate **Publish programme guide** workflow builds the 20 supported
country feeds every four hours. Each build covers programmes in progress
and upcoming programmes over a 12-hour window. The UK guide uses
DuckKota's `UK` country code. Coverage depends on the available source
listings and channel matches. The workflow also supports manual dispatch.

Start with the [country index](https://raw.githubusercontent.com/Amine-AO/iptv-health/guide-feed/index.json).
Each entry has relative `json` and `gzip` paths, an individual
`generated_at`, a `window_end` and a mapped channel count. The gzip file
requires explicit decompression. Country files use unique exact-name or
alias matches. A country refresh failure preserves its previous file and
adds its code to `refresh_failed` in the index.

The workflow caches source XMLTV files and sends conditional requests
when HTTP validators are available. An unchanged source can be reused to
build a fresh rolling window. Stream health deploys independently
through GitHub Pages.

For a local build with the app's existing mapping:

```sh
python guide.py --country US --xmltv us.xml.gz --catalog catalog.json \
  --mapping mapping.json --output guide/us.json
```

The catalog is DuckKota's country API response. The mapping is a JSON
object from DuckKota channel IDs to XMLTV IDs, for example
`{"Example.us":"12345"}`. The `--exact-names` pilot option matches only
unambiguous exact names or aliases. Use the app's mapping for production
coverage.

Each output has `generated_at`, `window_end` and a `channels` object keyed
by DuckKota channel ID. Each channel contains sorted
`[start_epoch_seconds, stop_epoch_seconds, title]` tuples. Programmes
overlapping the window are included, even if they started earlier. A failed
conversion leaves the previous local file in place.

For the TV, render the catalog first. Fetch the relevant guide in the
background, replace the cached file only after validating the response, and
use the previous copy on refresh failure until its window has expired.
