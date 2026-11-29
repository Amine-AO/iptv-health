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
