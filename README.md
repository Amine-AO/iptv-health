# IPTV Health

Hourly HTTP reachability checks for the full DuckKota IPTV catalog. This feed
uses the catalog's stream URLs, referrers and user agents. Guide data can be
fetched independently.

## Consume the feed

Read `health.json` at the GitHub Pages site root. It lists countries and their
relative JSON paths, the snapshot timestamp, coverage counts and probe outcomes.
Each country file maps DuckKota channel IDs to their stream records. Match an
entry by URL, or compute its stream ID when the same URL uses different headers.

The stream ID is the lowercase SHA-256 hex digest of a UTF-8 JSON array
`[url, referrer, user_agent]`. Use empty strings for missing values and compact
JSON with literal Unicode characters.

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
5. Prefer fresh `reachable` streams. If the feed is stale or unavailable, keep
   the catalog's usual order. If playback fails, try another stream.

Country files carry the same `generated_at` as the index. If they differ while
a deployment is propagating, retry on the next refresh. All timestamps are UTC.
Your EPG source and channel mapping stay independent of this feed.

| Stream status | Meaning |
| --- | --- |
| `reachable` | HTTP 200 or 206 with at least one byte received |
| `blocked` | HTTP 401, 403 or 451 from the runner's network |
| `missing` | HTTP 404 or 410 |
| `rate_limited` | HTTP 429 |
| `timeout` | Connection, read, or overall probe deadline expired |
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
mapping, and rejection of loopback destinations.
