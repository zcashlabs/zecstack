# Status site

A public status page for the fastz.cash wallet servers. The page is static files. A small collector makes the data from outside.

No hosting is set up here. `site/` works on any static host.

## See it now

```sh
python3 -m http.server 8000 --directory status-site/site
```

- <http://localhost:8000/>: live data from the collector (run it first, see below). Empty days show "No data".
- <http://localhost:8000/?data=data/mock-incident>: sample data with an outage, a failover and a lagging region.
- <http://localhost:8000/?data=data/mock>: sample data with no problems. The sample history is invented (90 days); the page says "Sample data".

## Parts

| Path | Purpose |
|---|---|
| `site/` | The page: `index.html`, `assets/` (CSS, JS, fonts, map), `data/`. No build step. |
| `site/data/status.json`, `history.json` | The data that the page reads by default. The collector writes them; they are not checked in. History starts at the first check. |
| `site/data/mock/`, `site/data/mock-incident/` | Sample data from `tools/make_mock.py`. Shown only with `?data=`. |
| `site/config.json` | Static list of the lightwalletd (lwd) nodes for the map: name, city, position. The page shows them as blue squares. They are not checked and are not in the table, the uptime or the verdict. |
| `collector/` | The collector (Go, standard library only) and `endpoints.json`, the list of endpoints. |
| `schema/` | JSON Schema for `status.json`, `history.json` and the optional inside aggregate. |
| `tools/make_mock.py` | Makes the sample data. |
| `tools/make_map.mjs` | Makes `site/assets/map.js`: sphere, graticule and land (Natural Earth, public domain) in the Equal Earth projection, as in the wallet-bench geo report. Needs d3-geo, topojson-client and world-atlas only when you make the map again; the page loads no library. |

## Data flow

```mermaid
flowchart LR
  c["Collector<br/>cron or CI, outside"] -- "gRPC, /health, PIR paths" --> e["Public names<br/>*.fastz.cash"]
  c -- "GetLatestBlock" --> r["Reference servers<br/>(not ours)"]
  i["Inside aggregate<br/>optional"] -. "small JSON file" .-> c
  c -- "status.json, history.json" --> s["Static host"]
  s --> p["Page in the browser"]
  p -. "Check from my connection" .-> e
```

1. The collector runs on a schedule, outside the private network. It uses only public names.
2. For each endpoint it makes one new TLS connection and sends: `GET /health`, gRPC `GetLightdInfo`, gRPC `GetLatestBlock`.
3. It asks the reference servers (other public lightwalletd servers) for their latest block. The highest answer is the network height.
4. It sends one `GET` to the public start path of each PIR product. HTTP 200 means ready. The answer contains the block height of the product data.
5. It reads `history.json` from the output directory, adds the check, and writes `status.json` and `history.json`. Each write is atomic.
6. The page gets `status.json` again after each interval and `history.json` when the status changes.

One run makes approximately 40 small requests.

### Status rules

| Status | Rule |
|---|---|
| `down` | No answer to wallet gRPC (after one more try). |
| `degraded` | More than `lag_blocks` behind the network, a tip hash that is different from the other servers, or slower than `slow_ms`. |
| `failover` | gRPC answers, but `/health` is not 200: the local server is not ready and a different region answers. Wallets work. |
| `operational` | All other cases. |

Uptime counts a check as up when wallets get an answer (all statuses but `down`). Failover and lag are counted separately.

The collector opens an incident after `confirm_checks` bad checks in sequence (default 2) and closes it at the first good check. To add an incident by hand (for example maintenance), write it in a JSON array in the format of `history.schema.json` and give the file with `-incidents`.

### Inside aggregate (optional)

The collector never reads private monitoring. If more data is necessary (for example which region answers for a failed region), a job inside can push a small file in the format of `schema/inside.schema.json`. Give its path or URL with `-inside`. The collector copies only the fields of the schema.

## Run the collector

```sh
cd status-site/collector
go build -o fastz-status-collector .
./fastz-status-collector -config endpoints.json -out ../site/data \
  -probe-name fra1 -probe-location "Frankfurt"
```

| Flag | Meaning |
|---|---|
| `-config` | Endpoint list, reference servers, PIR products, limits. |
| `-out` | Directory for `status.json` and `history.json`. Keep `history.json` between runs. |
| `-probe-name`, `-probe-location` | The page shows the location: latency is from that place. |
| `-inside` | Optional inside aggregate: file or URL. |
| `-incidents` | Optional file with incidents that an operator wrote. |
| `-loop` | Run again after each `interval_seconds`. Without it, the program does one run (for cron or CI). |

Test: `go test ./...`

## Change the endpoints

Edit `collector/endpoints.json`. The page reads names, labels and map positions from `status.json`; it has no endpoint list of its own. If the domain changes, change `connect-src` in the Content-Security-Policy of `site/index.html` too.

## The page

- No framework, no build, no cookies, no third-party requests on load. Approximately 45 kB compressed, with fonts and map.
- Light and dark mode: the system setting, or the Theme button.
- "Check from my connection" runs only when you press the button. The browser then contacts the global name, each region, and two other operators for comparison (`zec.rocks`, `status.zec.global`). Each target gets the same test: one request to open the connection, then the median of three. No target sends CORS headers, thus the page sees only "answer" or "no answer", and the time. It is a round-trip test, not a sync speed test.
- The Content-Security-Policy permits connections to `*.fastz.cash` and these two hosts only.
- On the map, the fill shows the server type (green square: ztreamer region; blue square: lwd node). A region with a problem gets an orange or red ring and a word in its label. Hover, focus or tap a marker for a card: status, name with copy, block, round trip from the probe, and the last 14 days of uptime (days without checks show as no data).
- The dotted lines are great-circle arcs: the shortest network that joins all regions (minimum spanning tree by distance), and each lwd node to its nearest region. They show geography, not measured routes. They do not move with `prefers-reduced-motion` or in a hidden tab.
- The map markers use the Equal Earth formula in `app.js` with the scale and translate that `make_map.mjs` wrote into `map.js`.
- When `status.json` is older than 3 intervals + 60 s, the page says that the data is old and does not show a green verdict.

## Brand

The look is the Zcash Labs "Sealed" identity from the ztreamer site (`ztreamer/site/site.css`, `site/brand/`): the same colours, the mark, Sora for headings and JetBrains Mono for labels (from `ztreamer/scripts/fonts`, SIL Open Font License, made smaller to Latin characters). The body text uses the system font. Gold is only in the mark. The light mode and the status colours are new: the ztreamer site is dark only.
