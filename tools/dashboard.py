"""Generate the Grafana dashboard. Usage: python3 tools/dashboard.py charts/zecstack/files/overview.json

Edit this file, not the JSON. `make dashboard` writes the JSON; a test checks that it matches.
"""
import json
import re
import sys

DS = {"type": "prometheus", "uid": "zecstack-prometheus"}
panels = []
y = 0
next_id = 1

# Traefik service label: "<namespace>-<service>-<port>@kubernetes". Drop the provider suffix.
WALLET = 'service!~".*acme-http-solver.*"'


# Zecstack metrics carry a "region" label (one release per region). The $region
# variable filters them; Traefik metrics have no region label.
ZECSTACK = re.compile(r'(?<!["\w])((?:zcash|ztreamer|zakura|sync|pir)_[a-z0-9_]+)(\{[^}]*\})?')


def regional(expr):
    expr = expr.replace('{__name__=', '{region=~"$region",__name__=')
    return ZECSTACK.sub(lambda m: m.group(1) + '{region=~"$region"' + (
        "," + m.group(2)[1:] if m.group(2) else "}"), expr)


def svc(expr):
    return f'label_replace({expr}, "service", "$1", "service", "(.*)@kubernetes")'


# Enhance pod names: "<release>-pir-enhance-worker-0.<svc>:9191" -> "worker-0".
def pod(expr):
    return f'label_replace({expr}, "pod", "$1", "instance", ".*pir-enhance-([a-z]+-[0-9]+)\\\\..*")'


def add(kind, title, w, h, targets, description="", unit="short", x=None, **extra):
    global next_id
    panel = {"id": next_id, "title": title, "type": kind, "description": description,
             "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
             "targets": [{"refId": chr(65 + i), "expr": regional(e), "legendFormat": l, **o}
                         for i, (e, l, *rest) in enumerate(targets) for o in [rest[0] if rest else {}]],
             "fieldConfig": {"defaults": {"unit": unit, **extra.pop("defaults", {})},
                             "overrides": extra.pop("overrides", [])},
             "options": extra.pop("options", {"legend": {"displayMode": "list", "placement": "bottom"}})}
    panel.update(extra)
    next_id += 1
    panels.append(panel)
    return panel


def row(title):
    global y, next_id
    panels.append({"id": next_id, "type": "row", "title": title, "collapsed": False,
                   "datasource": DS, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []})
    next_id += 1
    y += 1


def line(row_items, h=8):
    """Place panels left to right; widths must sum to 24."""
    global y
    x = 0
    for item in row_items:
        item["gridPos"]["x"], item["gridPos"]["y"] = x, y
        x += item["gridPos"]["w"]
    assert x == 24, [p["title"] for p in row_items]
    y += h


def thresholds(*steps):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in steps]}


def stat(title, w, targets, description="", unit="short", steps=((None, "blue"),), mappings=None,
         text="value", decimals=None, graph="area"):
    defaults = {"thresholds": thresholds(*steps), "color": {"mode": "thresholds"}}
    if mappings:
        defaults["mappings"] = mappings
    if decimals is not None:
        defaults["decimals"] = decimals
    return add("stat", title, w, 4, targets, description, unit, defaults=defaults,
               options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "colorMode": "background" if mappings else "value", "graphMode": graph,
                        "textMode": text, "justifyMode": "center", "orientation": "auto"})


def series(title, w, targets, description="", unit="short", stack=False, bars=False, h=8, **extra):
    custom = {"lineWidth": 1, "fillOpacity": 25 if stack else 10, "showPoints": "never",
              "spanNulls": True, "drawStyle": "bars" if bars else "line"}
    if stack:
        custom["stacking"] = {"mode": "normal", "group": "A"}
    defaults = {"custom": custom, **extra.pop("defaults", {})}
    return add("timeseries", title, w, h, targets, description, unit, defaults=defaults,
               options={"legend": {"displayMode": "table", "placement": "right", "calcs": ["lastNotNull", "max"]},
                        "tooltip": {"mode": "multi", "sort": "desc"}}, **extra)


READY = [{"type": "value", "options": {"0": {"text": "Not ready", "color": "red", "index": 0},
                                        "1": {"text": "Ready", "color": "green", "index": 1}}}]
UP = [{"type": "value", "options": {"0": {"text": "Down", "color": "red", "index": 0},
                                     "1": {"text": "Up", "color": "green", "index": 1}}}]


def timeline(title, w, targets, description="", h=6):
    return add("state-timeline", title, w, h, targets, description,
               defaults={"mappings": READY, "color": {"mode": "thresholds"},
                         "thresholds": thresholds((None, "red"), (1, "green")),
                         "custom": {"fillOpacity": 80, "lineWidth": 0}},
               options={"showValue": "never", "mergeValues": True, "rowHeight": 0.85,
                        "alignValue": "center", "legend": {"showLegend": False}})


PIR_PRODUCTS = 'pir_product_ready{role=~"query-server|enhance-ingress"}'

# ---------------------------------------------------------------- at a glance
row("At a glance")
line([
    stat("Chain tip", 4, [("max(zcash_chain_verified_block_height)", "")],
         "Highest block that the node has verified.", graph="none"),
    stat("Index lag", 4, [("max(max by (region) (zcash_chain_verified_block_height) - max by (region) (ztreamer_index_durable_block_height))", "")],
         "Blocks that the node has and the ztreamer index does not have yet, worst region. Wallets see the index height.",
         unit="none", steps=((None, "green"), (3, "orange"), (10, "red"))),
    stat("Node behind network", 4, [("max(sync_estimated_distance_to_tip)", "")],
         "The node's estimate of how many blocks the network is ahead.",
         unit="none", steps=((None, "green"), (5, "orange"), (50, "red"))),
    stat("Wallet requests", 4, [(f"sum(rate(traefik_service_requests_total{{{WALLET}}}[5m]))", "")],
         "Requests per second through the ingress controller, all nodes. Needs monitoring.traefik.",
         unit="reqps", decimals=2),
    stat("Server errors", 4, [(f'100 * sum(rate(traefik_service_requests_total{{{WALLET},code=~"5.."}}[5m])) '
                               f"/ clamp_min(sum(rate(traefik_service_requests_total{{{WALLET}}}[5m])), 1e-9)", "")],
         "Share of HTTP 5xx responses. A PIR product that is not ready answers 503.",
         unit="percent", decimals=1, steps=((None, "green"), (1, "orange"), (5, "red"))),
    stat("Certificate expiry", 4, [("min((traefik_tls_certs_not_after - time()) / 86400)", "")],
         "Days until the first public TLS certificate expires. cert-manager renews 30 days before.",
         unit="d", decimals=0, steps=((None, "red"), (14, "orange"), (25, "green")), graph="none"),
], h=4)
line([
    stat("PIR products", 14, [(f"max by (product) ({PIR_PRODUCTS})", "{{product}}")],
         "Wallet-facing readiness of each PIR product. With a split Enhance, the Enhance value is its ingress.",
         mappings=READY, steps=((None, "red"), (1, "green")), text="value_and_name", graph="none"),
    stat("Scrape targets", 10, [("min by (job, region) (up)", "{{job}} {{region}}")],
         "Down means Prometheus cannot read that job's metrics. It is not a wallet readiness check.",
         mappings=UP, steps=((None, "red"), (1, "green")), text="value_and_name", graph="none"),
], h=4)

# ---------------------------------------------------------------- wallet traffic
row("Wallet traffic (ingress controller)")
line([
    series("Requests by service", 12,
           [(svc(f"sum by (service) (rate(traefik_service_requests_total{{{WALLET}}}[5m]))"), "{{service}}")],
           "One series per Kubernetes Service. *-grpc is lightwalletd gRPC; *-pir-* is PIR.", "reqps", stack=True),
    series("Responses by status code", 12,
           [(f"sum by (code) (rate(traefik_service_requests_total{{{WALLET}}}[5m]))", "{{code}}")],
           "gRPC calls show code 2 here (HTTP/2 success class); the gRPC status is in the stream trailer.",
           "reqps", stack=True, bars=False,
           overrides=[{"matcher": {"id": "byRegexp", "options": "5.."},
                       "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": "red"}}]},
                      {"matcher": {"id": "byRegexp", "options": "4.."},
                       "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": "orange"}}]}]),
])
line([
    series("Bytes sent to wallets", 8,
           [(svc(f"sum by (service) (rate(traefik_service_responses_bytes_total{{{WALLET}}}[5m]))"), "{{service}}")],
           "Response bytes per second.", "Bps", stack=True),
    series("Mean request time", 8,
           [(svc(f"sum by (service) (rate(traefik_service_request_duration_seconds_sum{{{WALLET}}}[5m])) "
                 f"/ sum by (service) (rate(traefik_service_request_duration_seconds_count{{{WALLET}}}[5m]))"),
             "{{service}}")],
           "Mean time from request to the end of the response. Block streams count until the stream ends.", "s"),
    series("Open connections", 8,
           [("sum by (entrypoint) (traefik_open_connections)", "{{entrypoint}}")],
           "Open client connections per entry point, all nodes."),
])

# ---------------------------------------------------------------- PIR
row("PIR")
line([
    timeline("PIR product readiness over time", 12, [(f"max by (product) ({PIR_PRODUCTS})", "{{product}}")],
             "Red: the product refuses wallet requests (503) until its data and authority are fresh.", h=7),
    timeline("Enhance roles", 12, [(pod('pir_ready{job="pir-enhance"}'), "{{pod}}")],
             "Split Enhance only. Ingress needs a ready router; the router needs ready workers.", h=7),
], h=7)
line([
    series("PIR memory by process (anonymous)", 12,
           [("sum by (role) (pir_cgroup_anon_bytes{job!=\"pir-enhance\"})", "{{role}}"),
            (pod('pir_cgroup_anon_bytes{job="pir-enhance"}'), "enhance {{pod}}")],
           "Resident anonymous memory. File cache is not included; the kernel can reclaim it.", "bytes", stack=True),
    series("PIR memory against limit", 6,
           [("max by (role) (pir_cgroup_memory_bytes / pir_cgroup_memory_limit_bytes)", "{{role}}")],
           "Highest container memory use as a share of its limit, including file cache.", "percentunit",
           defaults={"max": 1, "min": 0, "thresholds": thresholds((None, "green"), (0.8, "orange"), (0.95, "red")),
                     "custom": {"thresholdsStyle": {"mode": "line"}, "lineWidth": 1, "fillOpacity": 10,
                                "showPoints": "never", "spanNulls": True}}),
    series("PIR memory-limit kills", 6,
           [("sum by (role) (pir_cgroup_oom_kills_total)", "{{role}}")],
           "Total kills by the container memory limit since the container started."),
])
line([
    series("Publisher backfill and chain height", 24,
           [("pir_backfill_height", "{{product}} journal"), ("pir_chain_height", "{{product}} node"),
            ("pir_publication_height", "{{product}} published")],
           "Publisher journal, node and last publication heights per product.", "none", h=7),
], h=7)

# ---------------------------------------------------------------- node and index
row("Node and index")
line([
    series("Chain heights", 8,
           [('max by (job, region) ({__name__="zcash_chain_verified_block_height",job=~"ztreamer|zakura"})', "{{region}} {{job}}"),
            ("max by (region) (ztreamer_index_durable_block_height)", "{{region}} index")],
           "Verified node height and durable index height.", "none"),
    series("Mempool", 8,
           [('max by (job, region) (zcash_mempool_size_transactions)', "{{region}} {{job}}")],
           "Transactions waiting in the node's mempool.", "short"),
    series("Peers", 8, [('max by (job, region) (zcash_net_peers{job=~"ztreamer|zakura"})', "{{region}} {{job}}")],
           "Connected Zcash peers."),
])
line([
    series("Peer network traffic", 8,
           [("sum by (region) (rate(zcash_net_in_bytes_total[5m]))", "{{region}} received"),
            ("-sum by (region) (rate(zcash_net_out_bytes_total[5m]))", "{{region}} sent")],
           "Zcash peer-to-peer bytes per second. Sent is below zero.", "Bps"),
    series("Node database size", 8, [("max by (region) (zakura_state_rocksdb_total_disk_size_bytes)", "{{region}}")],
           "Zakura state database size on disk, per region.", "bytes"),
    series("Index write time by stage", 8,
           [("sum by (region, stage) (rate(ztreamer_index_write_seconds_sum[5m])) / sum by (region, stage) (rate(ztreamer_index_write_seconds_count[5m]))", "{{region}} {{stage}}")],
           "Mean ztreamer index write time per stage.", "s"),
])

# ---------------------------------------------------------------- hosts
row("Hosts")
line([
    series("Host available memory", 8, [("min by (role) (pir_host_memory_available_bytes)", "{{role}} node")],
           "MemAvailable on the node of each PIR process.", "bytes"),
    series("PIR disk free space", 8, [("min by (role) (pir_disk_free_bytes)", "{{role}} volume")],
           "Free bytes on the filesystem of each PIR volume.", "bytes"),
    series("Source throughput", 8, [("sum by (region) (rate(ztreamer_pipeline_source_bytes[5m]))", "{{region}}")],
           "Bytes per second that ztreamer reads from its block source.", "Bps"),
])

dashboard = {"uid": "zecstack-overview", "title": "Zecstack overview", "schemaVersion": 39, "version": 4,
             "tags": ["zecstack"], "timezone": "browser", "refresh": "30s",
             "time": {"from": "now-6h", "to": "now"}, "editable": False,
             "templating": {"list": [{
                 "name": "region", "label": "Region", "type": "query", "datasource": DS,
                 "query": {"query": 'label_values(up{region!=""}, region)', "refId": "region"},
                 "definition": 'label_values(up{region!=""}, region)', "refresh": 2, "sort": 1,
                 "multi": True, "includeAll": True, "allValue": ".*",
                 "current": {"text": "All", "value": "$__all"}}]},
             "panels": panels}
# One panel per line keeps the JSON diff small.
head = json.dumps({k: v for k, v in dashboard.items() if k != "panels"}, indent=2)[:-2]
body = ",\n".join("    " + json.dumps(p, separators=(",", ":")) for p in panels)
with open(sys.argv[1], "w") as output:
    output.write(head + ',\n  "panels": [\n' + body + "\n  ]\n}\n")
