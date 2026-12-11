"""Generate the Grafana dashboards. Usage: python3 tools/dashboard.py charts/zecstack/files/dashboards

Edit this file, not the JSON. `make dashboard` writes the JSON; a test checks that it matches.

Dashboards (folder "Zecstack", linked to each other):
  overview   Start here: one row per area and per region, alerts, map, readiness, trends.
  traffic    Wallet requests through Traefik, by area, region, service and status; failover;
             load balancer health checks.
  zakura     Zakura nodes: sync, peers, mempool, RPC from ztreamer, state database.
  ztreamer   ztreamer: readiness, images, index heights, pipeline and write times, containers.
  pir        Wallet PIR: readiness, wallet requests, memory, publisher heights.
  hosts      Hosts and pods: CPU, memory, disks, RAID, network, containers, Kubernetes.

Hosts, containers, Kubernetes and per-region traffic need monitoring.cluster.
"""
import json
import re
import sys
from pathlib import Path

DS = {"type": "prometheus", "uid": "zecstack-prometheus"}

# Traefik service label: "<namespace>-<service>-<port>@kubernetes". Drop the provider suffix.
# Exclude *-testnet-* services from Mainnet panels; Testnet has its own section.
WALLET = 'service!~".*acme-http-solver.*|.*-testnet-.*"'
# The lightwalletd services get wallet gRPC and the load balancer health checks (GET /health).
# The Traefik label protocol="grpc" selects the wallet calls.
GRPC_SVC = 'service=~".*-(local|any)-9067@.*",service!~".*-testnet-.*"'
GRPC = GRPC_SVC + ',protocol="grpc"'
FAILOVER = 'service=~".*-any-9067@.*",service!~".*-testnet-.*"'
# PIR and all other HTTP services.
HTTP = 'service!~".*acme-http-solver.*|.*-(local|any)-9067@.*|.*-testnet-.*"'
PIR_SVC = 'service=~".*-pir-.*"'
# Testnet Traefik service selectors (separate Testnet section).
T_GRPC_SVC = 'service=~".*-testnet-.*-(local|any)-9067@.*"'
T_GRPC = T_GRPC_SVC + ',protocol="grpc"'
T_FAILOVER = 'service=~".*-testnet-.*-any-9067@.*"'
# Health checks, as the load balancer sees them: all HTTPS GET requests that have a route.
# Service metrics do not count the 503 that Traefik gives when the local ztreamer is not ready.
PROBE = 'entrypoint="websecure",protocol="http",method="GET",code!="404"'

# Metrics with a "region" label: zecstack jobs (one release per region) and the
# node/kubelet jobs (node label zecstack-region). The $region variable filters them.
# The optional "area" label (a group of regions, node label zecstack-area) works the
# same way with $area. Its "All" value ".*" also matches series without the label.
ZECSTACK = re.compile(r'(?<!["\w])((?:zcash|ztreamer|zakura|sync|pir|rpc|state|mempool|node|container)_[a-zA-Z0-9_]+)(\{[^}]*\})?')

# Node -> region map from node-exporter targets. Traefik pods carry only "node".
# topk: one row per node also while a label change gives the node two series (a range
# query that includes that time fails without it).
NODE_REGION = 'topk by (node) (1, group by (node, region, area) (node_uname_info{region!=""}))'
FILTER = 'region=~"$region",area=~"$area",network!="testnet"'


def regional(expr):
    expr = expr.replace('{__name__=', '{' + FILTER + ',__name__=')
    return ZECSTACK.sub(lambda m: m.group(1) + '{' + FILTER + (
        "," + m.group(2)[1:] if m.group(2) else "}"), expr)


def by_region(expr, labels="region"):
    """Sum a Traefik rate by region (or area) of the node that received the request."""
    return f"sum by ({labels}) ({expr} * on (node) group_left (region, area) {NODE_REGION})"


def svc(expr):
    return f'label_replace({expr}, "service", "$1", "service", "(.*)@kubernetes.*")'


# Enhance pod names: "<release>-pir-enhance-worker-0.<svc>:9191" -> "worker-0".
def pod(expr):
    return f'label_replace({expr}, "pod", "$1", "instance", ".*pir-enhance-([a-z]+-[0-9]+)\\\\..*")'


# kube-state-metrics series have namespace and pod, not region: join through the pod's node.
# (The release name is not always the region name.)
def pod_region(agg, expr, by="region"):
    return (f"{agg} by ({by}) ({expr} * on (namespace, pod) group_left (node) "
            f"max by (namespace, pod, node) (kube_pod_info) * on (node) group_left (region, area) {NODE_REGION})")


def thresholds(*steps):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in steps]}


def color(name, fixed):
    return {"matcher": {"id": "byName" if not name.startswith("/") else "byRegexp",
                        "options": name.strip("/")},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": fixed}}]}


HEALTH = [{"type": "value", "options": {"0": {"text": "Not ready", "color": "red", "index": 0},
                                         "1": {"text": "Ready, alert fires", "color": "orange", "index": 1},
                                         "2": {"text": "Ready", "color": "green", "index": 2}}}]
READY = [{"type": "value", "options": {"0": {"text": "Not ready", "color": "red", "index": 0},
                                        "1": {"text": "Ready", "color": "green", "index": 1}}}]
UP = [{"type": "value", "options": {"0": {"text": "Down", "color": "red", "index": 0},
                                     "1": {"text": "Up", "color": "green", "index": 1}}}]
RAID = [{"type": "value", "options": {"0": {"text": "OK", "color": "green", "index": 0}}},
        {"type": "range", "options": {"from": 1, "to": 99, "result": {"text": "Degraded", "color": "red", "index": 1}}}]

BOARDS = [
    ("overview", "Zecstack overview", "Start here. One row per region, firing alerts and trends."),
    ("traffic", "Zecstack wallet traffic", "Wallet requests through Traefik: regions, services, status codes, latency, failover."),
    ("zakura", "Zecstack Zakura nodes", "Zakura full nodes: sync, peers, mempool, RPC from ztreamer, state database."),
    ("ztreamer", "Zecstack ztreamer index", "ztreamer: index height and lag, pipeline and write times, containers."),
    ("pir", "Zecstack wallet PIR", "Wallet PIR: product readiness, memory, publisher heights."),
    ("hosts", "Zecstack hosts and pods", "Hosts (node-exporter), containers (kubelet) and Kubernetes objects (kube-state-metrics)."),
]


class Board:
    def __init__(self, key, title, description, node_var=False):
        self.key, self.title, self.description = key, title, description
        self.uid = f"zecstack-{key}"
        self.panels, self.y, self.next_id = [], 0, 1
        self.node_var = node_var

    # ------------------------------------------------------------ primitives
    def add(self, kind, title, w, h, targets, description="", unit="short", scoped=True, **extra):
        fmt = regional if scoped else (lambda e: e)
        panel = {"id": self.next_id, "title": title, "type": kind, "description": description,
                 "datasource": DS, "gridPos": {"x": 0, "y": self.y, "w": w, "h": h},
                 "targets": [{"refId": chr(65 + i), "expr": fmt(e), "legendFormat": l, **o}
                             for i, (e, l, *rest) in enumerate(targets) for o in [rest[0] if rest else {}]],
                 "fieldConfig": {"defaults": {"unit": unit, **extra.pop("defaults", {})},
                                 "overrides": extra.pop("overrides", [])},
                 "options": extra.pop("options", {"legend": {"displayMode": "list", "placement": "bottom"}})}
        panel.update(extra)
        self.next_id += 1
        self.panels.append(panel)
        return panel

    def row(self, title):
        self.panels.append({"id": self.next_id, "type": "row", "title": title, "collapsed": False,
                            "datasource": DS, "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1}, "panels": []})
        self.next_id += 1
        self.y += 1

    def line(self, items, h=8):
        """Place panels left to right; widths must sum to 24."""
        x = 0
        for item in items:
            item["gridPos"]["x"], item["gridPos"]["y"] = x, self.y
            x += item["gridPos"]["w"]
        assert x == 24, [p["title"] for p in items]
        self.y += h

    # ------------------------------------------------------------ panel kinds
    def stat(self, title, w, targets, description="", unit="short", steps=((None, "blue"),), mappings=None,
             text="value", decimals=None, graph="area", h=4, links=None, no_value=None, scoped=True):
        defaults = {"thresholds": thresholds(*steps), "color": {"mode": "thresholds"}}
        if no_value is not None:
            defaults["noValue"] = no_value
        if mappings:
            defaults["mappings"] = mappings
        if decimals is not None:
            defaults["decimals"] = decimals
        if links:
            defaults["links"] = links
        return self.add("stat", title, w, h, targets, description, unit, scoped=scoped, defaults=defaults,
                        options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                                 "colorMode": "background" if mappings else "value", "graphMode": graph,
                                 "textMode": text, "justifyMode": "center", "orientation": "auto"})

    def series(self, title, w, targets, description="", unit="short", stack=False, bars=False, h=8,
               legend="right", scoped=True, **extra):
        custom = {"lineWidth": 1, "fillOpacity": 25 if stack else 10, "showPoints": "never",
                  "spanNulls": True, "drawStyle": "bars" if bars else "line"}
        if stack:
            custom["stacking"] = {"mode": "normal", "group": "A"}
        defaults = extra.pop("defaults", {})
        defaults["custom"] = {**custom, **defaults.get("custom", {})}
        mode = "table" if legend == "right" else "list"
        return self.add("timeseries", title, w, h, targets, description, unit, scoped=scoped, defaults=defaults,
                        options={"legend": {"displayMode": mode, "placement": legend,
                                            "calcs": ["lastNotNull", "max"] if legend == "right" else []},
                                 "tooltip": {"mode": "multi", "sort": "desc"}}, **extra)

    def timeline(self, title, w, targets, description="", h=6, mappings=READY,
                 steps=((None, "red"), (1, "green")), scoped=True):
        return self.add("state-timeline", title, w, h, targets, description, scoped=scoped,
                        defaults={"mappings": mappings, "color": {"mode": "thresholds"},
                                  "thresholds": thresholds(*steps),
                                  "custom": {"fillOpacity": 80, "lineWidth": 0}},
                        options={"showValue": "never", "mergeValues": True, "rowHeight": 0.85,
                                 "alignValue": "center", "legend": {"showLegend": False}})

    @staticmethod
    def joined(key, columns, width=None):
        """Instant queries joined on `key`. columns: (expr, header, unit, extra field config).
        Gives targets, field overrides and transformations."""
        targets = [(e, "", {"instant": True, "range": False, "format": "table"}) for e, *_ in columns]
        overrides, rename, order = [], {}, {k: i for i, k in enumerate(key)}
        fields = [f"Value #{chr(65 + i)}" if len(columns) > 1 else "Value" for i in range(len(columns))]
        for i, (_, header, unit, *rest) in enumerate(columns):
            field = fields[i]
            rename[field] = header
            order[field] = len(key) + i
            props = [{"id": "unit", "value": unit}] + ([{"id": "custom.width", "value": width}] if width else [])
            for k, v in (rest[0] if rest else {}).items():
                props.append({"id": k, "value": v})
            overrides.append({"matcher": {"id": "byName", "options": field}, "properties": props})
        keep = key + fields
        return targets, overrides, [
            {"id": "merge", "options": {}},
            {"id": "organize", "options": {
                "excludeByName": {"Time": True},
                "includeByName": {k: True for k in keep},
                "indexByName": order, "renameByName": rename}}]

    def table(self, title, w, h, key, columns, description="", sort=None, links=None, width=None, scoped=True):
        """A table of instant queries joined on `key`. See joined()."""
        targets, overrides, transformations = self.joined(key, columns, width)
        if links:
            for name, url in links.items():
                overrides.append({"matcher": {"id": "byName", "options": name},
                                  "properties": [{"id": "links", "value": [{"title": url[0], "url": url[1]}]}]})
        return self.add("table", title, w, h, targets, description, scoped=scoped,
                        defaults={"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
                        overrides=overrides,
                        options={"showHeader": True, "cellHeight": "sm",
                                 "sortBy": [{"displayName": sort or key[0], "desc": False}]},
                        transformations=transformations)

    def geomap(self, title, w, h, columns, description="", color="Health", size=None):
        """One marker per region. columns: as table(), joined on region; they must give the
        fields Latitude and Longitude. The other fields show in the tooltip."""
        targets, overrides, transformations = self.joined(["region"], columns)
        style = {"color": {"field": color, "fixed": "dark-green"}, "opacity": 0.7,
                 "size": {"field": size, "fixed": 8, "min": 8, "max": 24} if size else {"fixed": 8, "min": 2, "max": 15},
                 "symbol": {"mode": "fixed", "fixed": "img/icons/marker/circle.svg"},
                 "symbolAlign": {"horizontal": "center", "vertical": "center"}, "rotation": {"fixed": 0, "min": -360, "max": 360, "mode": "mod"},
                 "text": {"mode": "field", "field": "region", "fixed": ""},
                 "textConfig": {"fontSize": 13, "offsetX": 0, "offsetY": -20, "textAlign": "center", "textBaseline": "middle"}}
        return self.add("geomap", title, w, h, targets, description,
                        defaults={"color": {"mode": "thresholds"}, "thresholds": thresholds((None, "blue")),
                                  "custom": {"hideFrom": {"legend": False, "tooltip": False, "viz": False}}},
                        overrides=overrides, transformations=transformations,
                        options={"view": {"id": "fit", "allLayers": True, "lat": 20, "lon": 10, "zoom": 2,
                                          "padding": 25, "maxZoom": 5},
                                 "controls": {"showZoom": True, "mouseWheelZoom": False, "showAttribution": True,
                                              "showScale": False, "showMeasure": False, "showDebug": False},
                                 "basemap": {"type": "default", "name": "Basemap", "config": {}},
                                 "layers": [{"type": "markers", "name": "Regions", "tooltip": True,
                                             "config": {"showLegend": False, "style": style},
                                             "location": {"mode": "coords", "latitude": "Latitude",
                                                          "longitude": "Longitude"}}],
                                 "tooltip": {"mode": "details"}})

    # ------------------------------------------------------------ output
    def json(self):
        def var(name, label, q):
            return {"name": name, "label": label, "type": "query", "datasource": DS,
                    "query": {"query": q, "refId": name}, "definition": q, "refresh": 2, "sort": 1,
                    "multi": True, "includeAll": True, "allValue": ".*",
                    "current": {"text": "All", "value": "$__all"}}
        variables = [var("area", "Area", 'label_values(up{area!=""}, area)'),
                     var("region", "Region", 'label_values(up{region!="",area=~"$area"}, region)')]
        if self.node_var:
            variables.append(var("node", "Node", 'label_values(node_uname_info{region=~"$region",area=~"$area"}, node)'))
        return {"uid": self.uid, "title": self.title, "description": self.description,
                "schemaVersion": 39, "version": 5,
                "tags": ["zecstack"], "timezone": "browser", "refresh": "30s",
                "time": {"from": "now-6h", "to": "now"}, "editable": False,
                "links": [{"type": "dashboards", "tags": ["zecstack"], "asDropdown": False, "title": "Zecstack",
                           "includeVars": True, "keepTime": True, "icon": "external link"}],
                "templating": {"list": variables}, "panels": self.panels}

    def write(self, directory):
        dashboard = self.json()
        # One panel per line keeps the JSON diff small.
        head = json.dumps({k: v for k, v in dashboard.items() if k != "panels"}, indent=2)[:-2]
        body = ",\n".join("    " + json.dumps(p, separators=(",", ":")) for p in self.panels)
        (Path(directory) / f"{self.key}.json").write_text(head + ',\n  "panels": [\n' + body + "\n  ]\n}\n")


# Chain height and publication height have different "product" values: join on region.
PUB_LAG = ("max by (region) (pir_chain_height) - on (region) group_right "
           "max by (region, product) (pir_publication_height)")
PIR_PRODUCTS = 'pir_product_ready{role=~"query-server|enhance-ingress"}'
HEIGHT = "max by (region) (zcash_chain_verified_block_height)"
INDEX_LAG = f"{HEIGHT} - max by (region) (ztreamer_index_durable_block_height)"
BEHIND_BEST = f"scalar(max(zcash_chain_verified_block_height)) - {HEIGHT}"
FS = 'fstype=~"ext4|xfs|btrfs|zfs"'
# Wallet requests: gRPC calls and PIR (HTTP). Not the health checks.
REQS = (f"(rate(traefik_service_requests_total{{{GRPC}}}[5m]) "
        f"or rate(traefik_service_requests_total{{{HTTP}}}[5m]))")
ERRORS = f'rate(traefik_service_requests_total{{{HTTP},code=~"5.."}}[5m])'
PROBES = f"rate(traefik_entrypoint_requests_total{{{PROBE}}}[5m])"
PROBES_FAILED = f'rate(traefik_entrypoint_requests_total{{{PROBE},code!~"2.."}}[5m])'
# Seconds since the node verified a block. The subquery has 1 minute steps: the value can be
# 2 minutes too low.
BLOCK_AGE = ('time() - max by (region) (max_over_time((timestamp(zcash_chain_verified_block_height{job=~"zakura|ztreamer"}) '
             'and changes(zcash_chain_verified_block_height{job=~"zakura|ztreamer"}[2m]) > 0)[3h:1m]))')
# "up" and "scrape_duration_seconds" have the target labels; regional() does not know them.
SCRAPE_TIME = f'max by (region) (scrape_duration_seconds{{region!="",{FILTER}}})'
NODE = 'node=~"$node"'
HAS_REGION = 'region!=""'


def node_container(agg, expr):
    """`agg` by region of `expr` for the Zakura container. `expr` has `{c}` for the container
    name. In remote mode it is the zakura container. A region without one runs an embedded Zakura
    (direct mode): then it is the ztreamer container."""
    return " or ".join(f"{agg} by (region) ({expr.format(c=c)})" for c in ("zakura", "ztreamer"))


def sel(*matchers):
    m = ",".join(x for x in matchers if x)
    return "{" + m + "}" if m else ""


def cpu(by, f=""):
    # Busy share of all CPU time, not 1 - idle per core: rate() of the CPU
    # counters can run a few percent fast on a host (scrape timing), which made
    # idle exceed the core count and an idle host read 0 %. A ratio cancels it.
    # It is also right for a series younger than the window.
    busy = f"sum by ({by}) (rate(node_cpu_seconds_total{sel('mode!=\"idle\"', f)}[5m]))"
    total = f"sum by ({by}) (rate(node_cpu_seconds_total{sel(f)}[5m]))"
    return f"{busy} / {total}"


def mem(by, f=""):
    return f"max by ({by}) (1 - node_memory_MemAvailable_bytes{sel(f)} / node_memory_MemTotal_bytes{sel(f)})"


def disk(by, f=""):
    return f"max by ({by}) (1 - node_filesystem_avail_bytes{sel(FS, f)} / node_filesystem_size_bytes{sel(FS, f)})"


def raid_missing(by, f=""):
    return f'max by ({by}) (node_md_disks_required{sel(f)} - ignoring (state) node_md_disks{sel('state="active"', f)})'


def retransmits(by, f=""):
    return (f"sum by ({by}) (rate(node_netstat_Tcp_RetransSegs{sel(f)}[5m])) "
            f"/ sum by ({by}) (rate(node_netstat_Tcp_OutSegs{sel(f)}[5m]))")


def pct(*steps):
    return {"thresholds": thresholds(*steps), "custom": {"cellOptions": {"type": "color-text"}}}


GRPC_BY_REGION = by_region(f"rate(traefik_service_requests_total{{{GRPC}}}[5m])")
GRPC_BY_AREA = by_region(f"rate(traefik_service_requests_total{{{GRPC}}}[5m])", "area")
READY_POD = 'kube_pod_status_ready{condition="true",namespace!~".*-testnet",pod=~".+-zecstack-0"}'
RESTARTS = 'increase(kube_pod_container_status_restarts_total{namespace!~".*-testnet",pod=~".+-zecstack.*"}[24h])'
HAS_AREA = 'area!=""'
READY_REGION = pod_region("max", READY_POD)
POD_AGE = "time() - " + pod_region("max", 'kube_pod_start_time{namespace!~".*-testnet",pod=~".+-zecstack-0"}')
# Separate Testnet queries (job="ztreamer-testnet", namespace=~".*-testnet").
T_READY_POD = 'kube_pod_status_ready{condition="true",namespace=~".*-testnet",pod=~".+-zecstack-0"}'
T_RESTARTS = 'increase(kube_pod_container_status_restarts_total{namespace=~".*-testnet",pod=~".+-zecstack.*"}[24h])'
T_READY_REGION = pod_region("max", T_READY_POD)
T_POD_AGE = "time() - " + pod_region("max", 'kube_pod_start_time{namespace=~".*-testnet",pod=~".+-zecstack-0"}')
T_HEIGHT = 'max by (region) (label_replace(zcash_chain_verified_block_height{job="ztreamer-testnet"}, "region", "$1", "testnet_region", "(.*)"))'
T_DURABLE = 'max by (region) (label_replace(ztreamer_index_durable_block_height{job="ztreamer-testnet"}, "region", "$1", "testnet_region", "(.*)"))'
T_INDEX_LAG = f"{T_HEIGHT} - {T_DURABLE}"
T_BEHIND_BEST = f'scalar(max(zcash_chain_verified_block_height{{job="ztreamer-testnet"}})) - {T_HEIGHT}'
T_BLOCK_AGE = ('time() - max by (region) (label_replace(max_over_time((timestamp(zcash_chain_verified_block_height{job="ztreamer-testnet"}) '
               'and changes(zcash_chain_verified_block_height{job="ztreamer-testnet"}[2m]) > 0)[3h:1m]), "region", "$1", "testnet_region", "(.*)"))')
T_PEERS = 'max by (region) (label_replace(zcash_net_peers{job="ztreamer-testnet"}, "region", "$1", "testnet_region", "(.*)"))'
T_GRPC_BY_REGION = f'({by_region(f"rate(traefik_service_requests_total{{{T_GRPC}}}[5m])")}) and on (region) {T_HEIGHT}'
T_FAILOVER_BY_REGION = f'({by_region(f"rate(traefik_service_requests_total{{{T_FAILOVER}}}[5m])")}) and on (region) {T_HEIGHT}'
# Map: readiness from kube-state-metrics; without it, from the ztreamer scrape.
MAP_READY = f'({READY_REGION} or max by (region) (up{{job="ztreamer",{FILTER}}}))'
ALERTING = f'count by (region) (ALERTS{{alertstate="firing",region!="",{FILTER}}})'
# 0: not ready. 1: ready and an alert with this region fires. 2: ready.
HEALTH_SCORE = f"2 * {MAP_READY} - (({MAP_READY} and on (region) {ALERTING}) or 0 * {MAP_READY})"


def p95(by):
    # ">= 0" removes NaN (no requests).
    return f"histogram_quantile(0.95, {by_region(f'rate(traefik_service_request_duration_seconds_bucket{{{GRPC}}}[5m])', by + ', le')}) >= 0"


def overview():
    b = Board("overview", *BOARDS[0][1:])
    b.row("Areas")
    b.line([b.table("Areas", 24, 6, ["area"], [
        (f"count by (area) (group by (area, region) (node_uname_info{{{HAS_AREA},{HAS_REGION}}}))", "Regions", "none"),
        (pod_region("sum", READY_POD, "area"), "gRPC ready", "none"),
        (GRPC_BY_AREA, "gRPC req/s", "reqps"),
        (f"({by_region(f'rate(traefik_service_requests_total{{{FAILOVER}}}[5m])', 'area')} or 0 * {GRPC_BY_AREA}) / ({GRPC_BY_AREA} > 0)",
         "Failover share", "percentunit", pct((None, "green"), (0.01, "orange"), (0.5, "red"))),
        (p95("area"), "gRPC p95", "s"),
        ("max by (area) (scalar(max(zcash_chain_verified_block_height)) - max by (area, region) (zcash_chain_verified_block_height))",
         "Worst behind best", "none", pct((None, "green"), (2, "orange"), (10, "red"))),
        (f"max by (area) ({cpu('area, region', HAS_AREA)})", "Max CPU", "percentunit", pct((None, "green"), (0.7, "orange"), (0.9, "red"))),
        (f"max by (area) ({mem('area, region', HAS_AREA)})", "Max memory", "percentunit", pct((None, "green"), (0.8, "orange"), (0.92, "red"))),
    ], "One row per area (a group of regions, node label zecstack-area; for example one Cloudflare continent "
       "load balancer). gRPC ready: number of regions in the area with a ready ztreamer. Max CPU and memory: "
       "the busiest region of the area. Click an area to filter all dashboards by it.",
        width=112, links={"area": ("Area", "/d/zecstack-overview?${__url_time_range}&var-area=${__value.raw}")})], h=6)
    b.row("Regions")
    b.line([b.table("Regions", 24, 9, ["region"], [
        (pod_region("max", READY_POD), "gRPC ready", "none",
         {"mappings": READY, "custom": {"cellOptions": {"type": "color-background"}}}),
        (HEIGHT, "Node height", "none"),
        (BEHIND_BEST, "Behind best", "none", pct((None, "green"), (2, "orange"), (10, "red"))),
        (f"({BLOCK_AGE}) and on (region) {HEIGHT}", "Block age", "s",
         pct((None, "green"), (300, "orange"), (900, "red")) | {"decimals": 0}),
        (INDEX_LAG, "Index lag", "none", pct((None, "green"), (15, "orange"), (30, "red"))),
        ('max by (region) (zcash_net_peers{job=~"zakura|ztreamer"})', "Peers", "none", pct((None, "red"), (3, "orange"), (8, "green"))),
        (by_region(f"rate(traefik_service_requests_total{{{GRPC}}}[5m])"), "gRPC req/s", "reqps"),
        (f"({by_region(f'rate(traefik_service_requests_total{{{FAILOVER}}}[5m])')} or 0 * {GRPC_BY_REGION}) / ({GRPC_BY_REGION} > 0)",
         "Failover share", "percentunit", pct((None, "green"), (0.01, "orange"), (0.5, "red"))),
        (cpu("region", HAS_REGION), "CPU", "percentunit", pct((None, "green"), (0.7, "orange"), (0.9, "red"))),
        (mem("region", HAS_REGION), "Memory", "percentunit", pct((None, "green"), (0.8, "orange"), (0.92, "red"))),
        (disk("region", HAS_REGION), "Disk", "percentunit", pct((None, "green"), (0.80, "orange"), (0.90, "red"))),
        (raid_missing("region", HAS_REGION), "RAID", "none", {"mappings": RAID, "custom": {"cellOptions": {"type": "color-background"}}}),
        (pod_region("sum", RESTARTS),
         "Restarts 24h", "none", pct((None, "green"), (1, "orange"), (5, "red")) | {"decimals": 0}),
        (POD_AGE, "Pod age", "s", {"decimals": 0}),
    ], "One row per region. gRPC ready is ztreamer readiness (freshness): when it is not ready, Traefik sends wallets "
       "to another region. Block age: time since the node verified a block (about 75 s between blocks). "
       "Failover share: share of gRPC requests on this region's node that went to another "
       "region's ztreamer. Pod age: time since the ztreamer pod started; the same low value in all regions "
       "shows a rollout. Click a region to open its node dashboard.",
        width=100, links={"region": ("Zakura node", "/d/zecstack-zakura?${__url_time_range}&var-region=${__value.raw}")})], h=9)

    b.row("At a glance")
    b.line([
        b.stat("Chain tip", 4, [("max(zcash_chain_verified_block_height)", "")],
               "Highest block that a node has verified.", graph="none"),
        b.stat("Firing alerts", 4, [('count(ALERTS{alertstate="firing"}) or vector(0)', "")],
               "Alerts that Alertmanager sends to Slack now. The list is below.",
               unit="none", steps=((None, "green"), (1, "red")), graph="none"),
        b.stat("Wallet requests", 4, [(f"sum({REQS})", "")],
               "Wallet gRPC and PIR requests per second through Traefik, all nodes. "
               "Health checks are not included.", unit="reqps", decimals=2),
        b.stat("Server errors", 4, [(f"100 * (sum({ERRORS}) or vector(0)) / clamp_min(sum({REQS}), 1e-9)", "")],
               "Share of HTTP 5xx responses. A PIR product that is not ready answers 503. "
               "Traefik does not show the status of gRPC calls.",
               unit="percent", decimals=1, steps=((None, "green"), (1, "orange"), (5, "red"))),
        b.stat("Certificate expiry", 4, [("min((traefik_tls_certs_not_after - time()) / 86400)", "")],
               "Days until the first public TLS certificate expires. cert-manager renews 30 days before.",
               unit="d", decimals=0, steps=((None, "red"), (14, "orange"), (25, "green")), graph="none"),
        b.stat("Worst index lag", 4, [(f"max({INDEX_LAG})", "")],
               "Blocks that a node has and its ztreamer index does not have yet, worst region. "
               "The durable index trails by about 10 blocks by design.",
               unit="none", steps=((None, "green"), (15, "orange"), (30, "red"))),
    ], h=4)
    b.line([
        b.stat("PIR products", 12, [(f"max by (product) ({PIR_PRODUCTS})", "{{product}}")],
               "Wallet-facing readiness of each PIR product. With a split Enhance, the Enhance value is its ingress.",
               mappings=READY, steps=((None, "red"), (1, "green")), text="value_and_name", graph="none"),
        b.stat("Scrape targets down", 12,
               [('count by (job) (up == 0)', "{{job}}", {"instant": True, "range": False})],
               "Metrics endpoints that Prometheus cannot read now, by job.",
               steps=((None, "green"), (1, "red")), text="value_and_name", graph="none", no_value="None"),
    ], h=4)
    b.line([b.table("Firing alerts", 24, 5, ["alertname", "severity", "region", "node", "pod"], [
        ('max by (alertname, severity, region, node, pod) (ALERTS{alertstate="firing"})', "Firing", "none"),
    ], "Alerts that fire now. Alertmanager also sends them to Slack.", sort="severity")], h=5)

    b.row("Map and readiness")
    b.line([
        b.geomap("Regions", 12, 9, [
            (HEALTH_SCORE, "Health", "none",
             {"mappings": HEALTH, "thresholds": thresholds((None, "red"), (1, "orange"), (2, "green"))}),
            (f"({GRPC_BY_REGION} or 0 * {MAP_READY})", "gRPC req/s", "reqps"),
            (BEHIND_BEST, "Behind best", "none"),
            (f"max by (region) (zecstack_region_latitude{{{FILTER}}})", "Latitude", "none"),
            (f"max by (region) (zecstack_region_longitude{{{FILTER}}})", "Longitude", "none"),
        ], "One marker per region that has a location (value location, or monitoring.regions[].location). "
           "Green: ztreamer is ready. Orange: ready, and an alert with this region fires. Red: not ready. "
           "Size: wallet gRPC requests per second. The browser loads the map tiles from the internet.",
            size="gRPC req/s"),
        b.timeline("ztreamer ready", 12, [(READY_REGION, "{{region}}")],
                   "Readiness of the ztreamer pod in each region. Red: the region does not serve wallets; "
                   "Traefik fails over and the health check gives 503. A gap: no data from the cluster.", h=9),
    ], h=9)
    b.row("Trends")
    b.line([
        b.series("gRPC requests by area", 8, [(GRPC_BY_AREA, "{{area}}")],
                 "Wallet gRPC requests per second by the area of the node that received them.", "reqps", stack=True),
        b.series("gRPC requests by region", 8,
                 [(by_region(f"rate(traefik_service_requests_total{{{GRPC}}}[5m])"), "{{region}}")],
                 "Wallet gRPC requests per second by the region of the node that received them "
                 "(Cloudflare steering).", "reqps", stack=True),
        b.series("Blocks behind the best region", 8, [(BEHIND_BEST, "{{region}}")],
                 "Highest verified height of all regions minus the height of each region. 0: in step.", "none"),
    ])
    b.line([
        b.series("Health checks failed", 8,
                 [(f"({by_region(PROBES_FAILED)} or 0 * {by_region(PROBES)}) / {by_region(PROBES)}", "{{region}}")],
                 "Share of load balancer health checks (GET on HTTPS) that did not get 200, by region. "
                 "Above 0: the load balancer can remove the region.", "percentunit",
                 defaults={"min": 0, "max": 1}),
        b.series("Scrape time by region", 8, [(SCRAPE_TIME, "{{region}}")],
                 "Longest time that Prometheus needs to read a target in the region. A rise shows a slow "
                 "or lossy network path to the region. At 10 s the scrape fails.", "s"),
        b.series("TCP retransmits by region", 8, [(retransmits("region", HAS_REGION), "{{region}}")],
                 "Share of TCP segments that the host sent again. A rise above the usual value of the "
                 "host shows packet loss.", "percentunit"),
    ])

    b.row("Testnet")
    b.line([
        b.stat("Testnet chain tip", 6, [('max(zcash_chain_verified_block_height{job="ztreamer-testnet"})', "")],
               "Highest Testnet block verified across Testnet nodes.", graph="none", scoped=False),
        b.stat("Testnet nodes ready", 6, [(f"sum({T_READY_POD})", "")],
               "Number of Testnet ztreamer pods currently ready.", unit="none",
               steps=((None, "red"), (1, "green")), graph="none", scoped=False),
        b.stat("Testnet gRPC requests", 6,
               [(f"sum(rate(traefik_service_requests_total{{{T_GRPC}}}[5m])) or vector(0)", "")],
               "Testnet wallet gRPC requests per second through Traefik.", unit="reqps", decimals=2, scoped=False),
        b.stat("Testnet worst index lag", 6, [(f"max({T_INDEX_LAG})", "")],
               "Blocks that a Testnet node has verified and its ztreamer durable index does not have yet.",
               unit="none", steps=((None, "green"), (15, "orange"), (30, "red")), scoped=False),
    ], h=4)
    b.line([b.table("Testnet regions", 24, 6, ["region"], [
        (T_READY_REGION, "gRPC ready", "none",
         {"mappings": READY, "custom": {"cellOptions": {"type": "color-background"}}}),
        (T_HEIGHT, "Node height", "none"),
        (T_BEHIND_BEST, "Behind best", "none", pct((None, "green"), (2, "orange"), (10, "red"))),
        (f"({T_BLOCK_AGE}) and on (region) {T_HEIGHT}", "Block age", "s",
         pct((None, "green"), (300, "orange"), (900, "red")) | {"decimals": 0}),
        (T_INDEX_LAG, "Index lag", "none", pct((None, "green"), (15, "orange"), (30, "red"))),
        (T_PEERS, "Peers", "none", pct((None, "red"), (3, "orange"), (8, "green"))),
        (T_GRPC_BY_REGION, "gRPC req/s", "reqps"),
        (f"({T_FAILOVER_BY_REGION} or 0 * {T_GRPC_BY_REGION}) / ({T_GRPC_BY_REGION} > 0)",
         "Failover share", "percentunit", pct((None, "green"), (0.01, "orange"), (0.5, "red"))),
        (pod_region("sum", T_RESTARTS), "Restarts 24h", "none",
         pct((None, "green"), (1, "orange"), (5, "red")) | {"decimals": 0}),
        (T_POD_AGE, "Pod age", "s", {"decimals": 0}),
    ], "Isolated section for Testnet nodes (job ztreamer-testnet, namespace *-testnet). "
       "Independent of Mainnet area/region filters.", width=112, scoped=False)], h=6)
    b.line([
        b.timeline("Testnet ztreamer ready", 8, [(T_READY_REGION, "{{region}}")],
                   "Readiness of each Testnet ztreamer pod.", h=7, scoped=False),
        b.series("Testnet gRPC requests by region", 8, [(T_GRPC_BY_REGION, "{{region}}")],
                 "Testnet wallet gRPC requests per second by receiving node region.", "reqps", stack=True, h=7, scoped=False),
        b.series("Testnet blocks behind best", 8, [(T_BEHIND_BEST, "{{region}}")],
                 "Highest Testnet verified height minus each Testnet region's height. 0: in step.", "none", h=7, scoped=False),
    ], h=7)
    return b


def traffic():
    b = Board("traffic", *BOARDS[1][1:])
    b.row("Summary")
    b.line([
        b.stat("Wallet requests", 6, [(f"sum({REQS})", "")],
               "Wallet gRPC and PIR requests per second, all nodes. Health checks are not included.",
               unit="reqps", decimals=2),
        b.stat("Served by other region", 6,
               [(f"sum(rate(traefik_service_requests_total{{{FAILOVER}}}[5m])) / clamp_min(sum(rate(traefik_service_requests_total{{{GRPC}}}[5m])), 1e-9)", "")],
               "Share of gRPC requests that Traefik sent to another region's ztreamer, because the local one "
               "was not ready.", unit="percentunit", decimals=1,
               steps=((None, "green"), (0.01, "orange"), (0.5, "red"))),
        b.stat("Server errors", 6, [(f"(sum({ERRORS}) or vector(0)) / clamp_min(sum({REQS}), 1e-9)", "")],
               "Share of HTTP 5xx responses (PIR). Traefik does not show the status of gRPC calls.",
               unit="percentunit", decimals=2,
               steps=((None, "green"), (0.01, "orange"), (0.05, "red"))),
        b.stat("Open connections", 6, [('sum(traefik_open_connections{entrypoint="websecure"})', "")],
               "Open HTTPS client connections, all nodes.", graph="area"),
    ], h=4)
    b.row("By area (node that received the request)")
    b.line([
        b.series("Requests by area", 8, [(by_region(REQS, "area"), "{{area}}")],
                 "Wallet requests per second by the area of the receiving node.", "reqps", stack=True),
        b.series("Served by another region, by area", 8,
                 [(by_region(f"rate(traefik_service_requests_total{{{FAILOVER}}}[5m])", "area"), "{{area}}")],
                 "gRPC requests that Traefik sent to another region's ztreamer, by area of the receiving node.",
                 "reqps", stack=True),
        b.series("Latency p95 by area", 8, [(p95("area"), "{{area}}")],
                 "95th percentile of gRPC request time by area. Long block streams make it high.", "s"),
    ])
    b.row("By region (node that received the request)")
    b.line([
        b.series("Requests by region", 12, [(by_region(REQS), "{{region}}")],
                 "Cloudflare sends each wallet to one region. Traefik on that node counts it.", "reqps", stack=True),
        b.series("Requests served by another region", 12,
                 [(by_region(f"rate(traefik_service_requests_total{{{FAILOVER}}}[5m])"), "{{region}}")],
                 "gRPC requests that went to another region's ztreamer (failover). Usually 0.", "reqps", stack=True),
    ])
    b.line([
        b.series("Latency p50 by region", 8,
                 [(f"histogram_quantile(0.5, {by_region(f'rate(traefik_service_request_duration_seconds_bucket{{{GRPC}}}[5m])', 'region, le')})", "{{region}}")],
                 "Median gRPC request time. Buckets: 0.1, 0.3, 1.2, 5 s; values between are estimates. "
                 "Block streams count until the stream ends.", "s"),
        b.series("Latency p95 by region", 8,
                 [(p95("region"), "{{region}}")],
                 "95th percentile of gRPC request time. Long block streams make it high.", "s"),
        b.timeline("Local ztreamer reachable", 8,
                   [(f"min by (region) (traefik_service_server_up{{service=~\".*-local-9067@.*\",service!~\".*-testnet-.*\"}} * on (node) group_left (region) {NODE_REGION})", "{{region}}")],
                   "Traefik health check of the ztreamer on each region's node. Red: Traefik fails over.", h=8),
    ])
    b.row("Health checks (GET /health from the load balancer)")
    health = GRPC_SVC + ',protocol="http"'
    b.line([
        b.series("Health checks received", 8, [(by_region(PROBES), "{{region}}")],
                 "HTTPS GET requests per second on each region's node (not 404). With no other GET traffic, "
                 "these are the load balancer health checks. A drop: the checks do not reach the region.",
                 "reqps"),
        b.series("Health checks failed", 8, [(by_region(PROBES_FAILED, "region, code"), "{{region}} {{code}}")],
                 "Health checks that did not get 200, per second. 503: the ztreamer on the node is not ready. "
                 "502 and 504: ztreamer did not answer. 499: the client closed the connection.",
                 "reqps", stack=True),
        b.series("Health check time", 8,
                 [(by_region(f"rate(traefik_service_request_duration_seconds_sum{{{health}}}[5m])") + " / "
                   + by_region(f"rate(traefik_service_request_duration_seconds_count{{{health}}}[5m])"),
                   "{{region}}")],
                 "Mean time of ztreamer to answer a health check through Traefik. It shows a slow ztreamer "
                 "also when no wallet sends requests.", "s"),
    ])
    b.row("By service and status")
    b.line([
        b.series("Requests by service", 12,
                 [(svc(f"sum by (service) ({REQS})"), "{{service}}")],
                 "One series per Traefik service. *-local-9067 and *-any-9067: lightwalletd gRPC (local node, "
                 "failover). *-pir-*: PIR.", "reqps", stack=True),
        b.series("Responses by status code", 12,
                 [(f"sum by (code) ({REQS})", "{{code}}")],
                 "HTTP status of PIR requests. gRPC calls show the code 2 for each status: Traefik does "
                 "not read the gRPC status from the stream trailer.",
                 "reqps", stack=True,
                 overrides=[color("/5../", "red"), color("/4../", "orange")]),
    ])
    b.line([
        b.series("Server errors by region", 8,
                 [(by_region(ERRORS), "{{region}}")],
                 "HTTP 5xx responses per second (PIR). (Traefik does not count gRPC stream bytes, so there is no byte panel.)",
                 "reqps", stack=True),
        b.series("Mean request time by service", 8,
                 [(svc(f"sum by (service, protocol) (rate(traefik_service_request_duration_seconds_sum{{{WALLET}}}[5m])) "
                       f"/ sum by (service, protocol) (rate(traefik_service_request_duration_seconds_count{{{WALLET}}}[5m]))"),
                   "{{service}} {{protocol}}")],
                 "Mean time from request to the end of the response. On the lightwalletd services, "
                 "http is the health checks and grpc is the wallets.", "s"),
        b.series("Open connections by node", 8,
                 [('sum by (node) (traefik_open_connections{entrypoint="websecure"})', "{{node}}")],
                 "Open HTTPS client connections per node."),
    ])
    b.line([b.table("TLS certificates", 24, 7, ["cn"], [
        ("min by (cn) ((traefik_tls_certs_not_after - time()) / 86400)", "Days left", "d",
         {"decimals": 0, **pct((None, "red"), (14, "orange"), (25, "green"))}),
    ], "Certificates that Traefik serves. cert-manager renews 30 days before expiry.", sort="Days left")], h=7)
    return b


def zakura():
    b = Board("zakura", *BOARDS[2][1:])
    b.row("Sync")
    b.line([
        b.series("Verified height", 8, [('max by (region) (zcash_chain_verified_block_height{job=~"zakura|ztreamer"})', "{{region}}")],
                 "Highest verified block per region.", "none"),
        b.series("Behind the network", 8, [("max by (region) (sync_estimated_distance_to_tip)", "{{region}}")],
                 "The node's estimate of how many blocks the network is ahead.", "none"),
        b.series("Blocks verified per hour", 8,
                 [('sum by (region) (increase(zcash_chain_verified_block_total{job=~"zakura|ztreamer"}[1h]))', "{{region}}")],
                 "About 48 per hour at the tip (75 s blocks).", "none"),
    ])
    b.line([
        b.series("Time since the last block", 12, [(BLOCK_AGE, "{{region}}")],
                 "Seconds since each node verified a block. Blocks come every 75 s on average. All regions "
                 "high: the network is slow. One region high: its node has a problem.", "s",
                 defaults={"thresholds": thresholds((None, "green"), (900, "red")),
                           "custom": {"thresholdsStyle": {"mode": "line"}}}),
        b.stat("Node end of support", 12,
               [(f"min by (region) (end_of_support_remaining_blocks{{{FILTER}}}) * 75", "{{region}}")],
               "Time until this Zakura release stops (end of support height, 75 s per block). "
               "Install a newer image before this time.", unit="s", decimals=0,
               steps=((None, "red"), (14 * 86400, "orange"), (30 * 86400, "green")),
               text="value_and_name", graph="none", h=8),
    ])
    b.line([
        b.series("Block verify time", 12,
                 [('sum by (region) (rate(sync_block_verify_duration_seconds_sum{result="success"}[15m])) / '
                   'sum by (region) (rate(sync_block_verify_duration_seconds_count{result="success"}[15m]))', "{{region}}")],
                 "Mean time to verify one block.", "s"),
        b.series("State commit time", 12,
                 [("sum by (region) (rate(state_contextual_total_duration_seconds_sum[15m])) / "
                   "sum by (region) (rate(state_contextual_total_duration_seconds_count[15m]))", "{{region}} contextual"),
                  ("sum by (region) (rate(zakura_state_rocksdb_batch_commit_duration_seconds_sum[15m])) / "
                   "sum by (region) (rate(zakura_state_rocksdb_batch_commit_duration_seconds_count[15m]))", "{{region}} RocksDB batch")],
                 "Mean contextual verification and database write time per block.", "s"),
    ])
    b.row("Peers")
    b.line([
        b.series("Connected peers", 8, [('max by (region) (zcash_net_peers{job=~"zakura|ztreamer"})', "{{region}}")],
                 "Connected Zcash peers."),
        b.series("Handshake failures", 8,
                 [("sum by (region, reason) (rate(zcash_net_peer_handshake_failures_total[15m]))", "{{region}} {{reason}}")],
                 "Failed peer handshakes per second, by reason.", "ops"),
        b.series("Peer network traffic", 8,
                 [('sum by (region) (rate(zcash_net_in_bytes_total{job=~"zakura|ztreamer"}[5m]))', "{{region}} received"),
                  ('-sum by (region) (rate(zcash_net_out_bytes_total{job=~"zakura|ztreamer"}[5m]))', "{{region}} sent")],
                 "Zcash peer-to-peer bytes per second. Sent is below zero.", "Bps"),
    ])
    b.row("Mempool")
    b.line([
        b.series("Mempool transactions", 8, [('max by (region) (zcash_mempool_size_transactions{job=~"zakura|ztreamer"})', "{{region}}")],
                 "Transactions in the mempool."),
        b.series("Mempool size", 8, [('max by (region) (zcash_mempool_size_bytes{job=~"zakura|ztreamer"})', "{{region}}")],
                 "Serialized size of the mempool.", "bytes"),
        b.series("Mempool verified and rejected", 8,
                 [("sum by (region) (rate(mempool_verified_transactions_total[15m]))", "{{region}} verified"),
                  ("sum by (region) (rate(mempool_failed_verify_tasks_total[15m]))", "{{region}} failed")],
                 "Transactions per second.", "ops"),
    ])
    b.row("Node JSON-RPC")
    b.line([
        b.series("RPC requests by method", 12,
                 [("sum by (region, method) (rate(rpc_requests_total[5m]))", "{{region}} {{method}}")],
                 "JSON-RPC calls per second. Remote mode: ztreamer reads blocks and the mempool here. Direct mode: ztreamer reads in-process; only the PIR publisher calls RPC.", "reqps", stack=True),
        b.series("RPC errors by method", 6,
                 [('sum by (region, method) (rate(rpc_requests_total{status="error"}[5m]))', "{{region}} {{method}}")],
                 "Failed calls per second. getblock for a height above the tip is normal at the tip.", "reqps"),
        b.series("RPC p95 time", 6,
                 [('max by (region, method) (rpc_request_duration_seconds{quantile="0.95"})', "{{region}} {{method}}")],
                 "95th percentile time per method (node summary).", "s"),
    ])
    b.row("State database")
    b.line([
        b.series("Database size", 8, [("max by (region) (zakura_state_rocksdb_total_disk_size_bytes)", "{{region}}")],
                 "RocksDB size on disk.", "bytes"),
        b.series("Compaction pending", 8, [("max by (region) (zakura_state_rocksdb_compaction_pending_bytes)", "{{region}}")],
                 "Bytes that RocksDB must compact. A steady rise means the disk cannot keep up.", "bytes"),
        b.series("Database memory", 8,
                 [("max by (region) (zakura_state_rocksdb_total_memory_size_bytes)", "{{region}} total"),
                  ("max by (region) (zakura_state_rocksdb_block_cache_usage_bytes)", "{{region}} block cache")],
                 "RocksDB memory: memtables, block cache and index.", "bytes"),
    ])
    b.row("Container")
    b.line([
        b.series("Zakura CPU", 12, [(node_container("sum", 'rate(container_cpu_usage_seconds_total{{container="{c}",namespace!~".*-testnet"}}[5m])'), "{{region}}")],
                 "CPU cores of the zakura container. With an embedded Zakura (direct mode): the ztreamer container.", "short"),
        b.series("Zakura memory", 12, [(node_container("max", 'container_memory_working_set_bytes{{container="{c}",namespace!~".*-testnet"}}'), "{{region}}")],
                 "Working set of the zakura container (the value the kernel uses for the limit). With an embedded Zakura (direct mode): the ztreamer container.", "bytes"),
    ])
    return b


def ztreamer():
    b = Board("ztreamer", *BOARDS[3][1:])
    b.row("Readiness and images")
    pods = "region, pod, container, image"
    info = 'kube_pod_container_info{namespace!~".*-testnet",pod=~".+-zecstack.*"}'
    b.line([
        b.timeline("ztreamer ready", 10, [(READY_REGION, "{{region}}")],
                   "Readiness of the ztreamer pod in each region. Not ready: the gRPC health check fails, "
                   "for example when the served tip is too old (freshness).", h=8),
        b.table("Containers", 14, 8, ["region", "pod", "container", "image"], [
            (pod_region("max", f"{info} * on (namespace, pod) group_left () "
                               "(time() - max by (namespace, pod) (kube_pod_start_time))", pods), "Pod age", "s",
             {"decimals": 0, "custom.width": 100}),
            (pod_region("max", f"{info} * on (namespace, pod, container) group_left () "
                               "max by (namespace, pod, container) (kube_pod_container_status_restarts_total)", pods),
             "Restarts", "none", pct((None, "green"), (1, "orange"), (5, "red")) | {"custom.width": 100}),
        ], "Image and age of each zecstack container. Use it to see which build runs in each region "
           "and which pods started again."),
    ])
    b.row("Index")
    b.line([
        b.series("Node and index height", 12,
                 [(HEIGHT, "{{region}} node"), ("max by (region) (ztreamer_index_durable_block_height)", "{{region}} index")],
                 "Verified node height and durable index height.", "none"),
        b.series("Index lag", 12, [(INDEX_LAG, "{{region}}")],
                 "Blocks that the node has and the durable index does not have yet. About 10 by design; "
                 "wallets see the tip.", "none",
                 defaults={"thresholds": thresholds((None, "green"), (30, "red")),
                           "custom": {"thresholdsStyle": {"mode": "line"}}}),
    ])
    b.row("Pipeline")
    b.line([
        b.series("Index write time by stage", 12,
                 [("sum by (region, stage) (rate(ztreamer_index_write_seconds_sum[5m])) / sum by (region, stage) (rate(ztreamer_index_write_seconds_count[5m]))", "{{region}} {{stage}}")],
                 "Mean index write time per stage.", "s"),
        b.series("Pipeline stage time", 12,
                 [("sum by (region, stage) (rate(ztreamer_pipeline_stage_seconds_sum[5m])) / sum by (region, stage) (rate(ztreamer_pipeline_stage_seconds_count[5m]))", "{{region}} {{stage}}")],
                 "Mean time per historical pipeline stage.", "s"),
    ])
    b.line([
        b.series("Commit and encode time", 8,
                 [("sum by (region) (rate(ztreamer_pipeline_commit_seconds_sum[5m])) / sum by (region) (rate(ztreamer_pipeline_commit_seconds_count[5m]))", "{{region}} commit"),
                  ("sum by (region) (rate(ztreamer_pipeline_encode_seconds_sum[5m])) / sum by (region) (rate(ztreamer_pipeline_encode_seconds_count[5m]))", "{{region}} encode")],
                 "Mean batch commit and encode time.", "s"),
        b.series("Source throughput", 8, [("sum by (region) (rate(ztreamer_pipeline_source_bytes[5m]))", "{{region}}")],
                 "Bytes per second that ztreamer reads from its block source.", "Bps"),
        b.series("Seal re-reads", 8, [("sum by (region) (rate(ztreamer_index_write_seal_read_blocks[15m]))", "{{region}}")],
                 "Mutable blocks per second that index writes read again to seal a range.", "ops"),
    ])
    b.row("Container")
    b.line([
        b.series("ztreamer CPU", 8, [('sum by (region) (rate(container_cpu_usage_seconds_total{container="ztreamer",namespace!~".*-testnet"}[5m]))', "{{region}}")],
                 "CPU cores that the ztreamer container uses."),
        b.series("ztreamer memory", 8, [('max by (region) (container_memory_working_set_bytes{container="ztreamer",namespace!~".*-testnet"})', "{{region}}")],
                 "Working set of the ztreamer container.", "bytes"),
        b.series("ztreamer disk I/O", 8,
                 [('sum by (region) (rate(container_fs_reads_bytes_total{container="ztreamer",namespace!~".*-testnet"}[5m]))', "{{region}} read"),
                  ('-sum by (region) (rate(container_fs_writes_bytes_total{container="ztreamer",namespace!~".*-testnet"}[5m]))', "{{region}} write")],
                 "Block device bytes per second. Write is below zero.", "Bps"),
    ])
    return b


def pir():
    b = Board("pir", *BOARDS[4][1:])
    b.row("Readiness")
    b.line([
        b.timeline("PIR product readiness", 12, [(f"max by (product) ({PIR_PRODUCTS})", "{{product}}")],
                   "Red: the product refuses wallet requests (503) until its data and authority are fresh.", h=7),
        b.timeline("Enhance roles", 12, [(pod('pir_ready{job="pir-enhance"}'), "{{pod}}")],
                   "Split Enhance only. Ingress needs a ready router; the router needs ready workers.", h=7),
    ], h=7)
    b.row("Wallet requests")
    b.line([
        b.series("PIR requests by service and status", 12,
                 [(svc(f"sum by (service, code) (rate(traefik_service_requests_total{{{PIR_SVC}}}[5m]))"),
                   "{{service}} {{code}}")],
                 "PIR requests per second through Traefik. 503: the product is not ready.",
                 "reqps", stack=True, overrides=[color("/.* 5../", "red"), color("/.* 4../", "orange")]),
        b.series("PIR request time", 12,
                 [(svc(f"sum by (service) (rate(traefik_service_request_duration_seconds_sum{{{PIR_SVC}}}[5m])) "
                       f"/ sum by (service) (rate(traefik_service_request_duration_seconds_count{{{PIR_SVC}}}[5m]))"),
                   "{{service}}")],
                 "Mean time of a PIR request, from request to the end of the response.", "s"),
    ])
    b.row("Memory")
    b.line([
        b.series("PIR memory by process (anonymous)", 12,
                 [("sum by (role) (pir_cgroup_anon_bytes{job!=\"pir-enhance\"})", "{{role}}"),
                  (pod('pir_cgroup_anon_bytes{job="pir-enhance"}'), "enhance {{pod}}")],
                 "Resident anonymous memory. File cache is not included; the kernel can reclaim it.", "bytes", stack=True),
        b.series("PIR memory against limit", 6,
                 [("max by (role) (pir_cgroup_memory_bytes / pir_cgroup_memory_limit_bytes)", "{{role}}")],
                 "Highest container memory use as a share of its limit, including file cache.", "percentunit",
                 defaults={"max": 1, "min": 0, "thresholds": thresholds((None, "green"), (0.8, "orange"), (0.95, "red")),
                           "custom": {"thresholdsStyle": {"mode": "line"}}}),
        b.series("PIR memory-limit kills", 6,
                 [("sum by (role) (pir_cgroup_oom_kills_total)", "{{role}}")],
                 "Total kills by the container memory limit since the container started."),
    ])
    b.row("Publisher")
    b.line([
        b.series("Publisher backfill and chain height", 16,
                 [("pir_backfill_height", "{{product}} journal"), ("pir_chain_height", "{{product}} node"),
                  ("pir_publication_height", "{{product}} published")],
                 "Publisher journal, node and last publication heights per product.", "none"),
        b.series("Publication lag", 8,
                 [(PUB_LAG, "{{region}} {{product}}")],
                 "Blocks between the node and the last publication. Alert above 20.", "none"),
    ])
    b.row("Volumes")
    b.line([
        b.series("Host available memory", 12, [("min by (role) (pir_host_memory_available_bytes)", "{{role}} node")],
                 "MemAvailable on the node of each PIR process.", "bytes"),
        b.series("PIR disk free space", 12, [("min by (role) (pir_disk_free_bytes)", "{{role}} volume")],
                 "Free bytes on the filesystem of each PIR volume.", "bytes"),
    ])
    return b


def hosts():
    b = Board("hosts", *BOARDS[5][1:], node_var=True)
    n = sel(NODE)
    b.row("Hosts")
    b.line([b.table("Hosts", 24, 10, ["node", "region"], [
        (cpu("node, region", NODE), "CPU", "percentunit",
         pct((None, "green"), (0.7, "orange"), (0.9, "red"))),
        (f'max by (node, region) (node_load5{n}) / count by (node, region) (node_cpu_seconds_total{{mode="idle",{NODE}}})',
         "Load / core", "none", pct((None, "green"), (1, "orange"), (2, "red")) | {"decimals": 2}),
        (mem("node, region", NODE), "Memory", "percentunit",
         pct((None, "green"), (0.8, "orange"), (0.92, "red"))),
        (f'max by (node, region) (node_filesystem_size_bytes{{{FS},mountpoint="/",{NODE}}})', "Root size", "bytes"),
        (f'max by (node, region) (1 - node_filesystem_avail_bytes{{{FS},mountpoint="/",{NODE}}} / node_filesystem_size_bytes{{{FS},mountpoint="/",{NODE}}})',
         "Root used", "percentunit", pct((None, "green"), (0.80, "orange"), (0.90, "red"))),
        (f'min by (node, region) (node_filesystem_avail_bytes{{{FS},mountpoint="/",{NODE}}} '
         f'/ (-deriv(node_filesystem_avail_bytes{{{FS},mountpoint="/",{NODE}}}[1d]) > 0))',
         "Root full in", "s", pct((None, "red"), (7 * 86400, "orange"), (30 * 86400, "green")) | {"decimals": 0}),
        (raid_missing("node, region", NODE), "RAID", "none",
         {"mappings": RAID, "custom": {"cellOptions": {"type": "color-background"}}}),
        (f'max by (node, region) (node_hwmon_temp_celsius{{chip=~".*nvme.*",{NODE}}})', "NVMe max", "celsius",
         pct((None, "green"), (60, "orange"), (70, "red"))),
        (retransmits("node, region", NODE), "TCP retransmits", "percentunit",
         pct((None, "green"), (0.04, "orange"), (0.1, "red")) | {"decimals": 2}),
        (f'max by (node, region) (scrape_duration_seconds{{job="node",{FILTER},{NODE}}})', "Scrape time", "s",
         pct((None, "green"), (1, "orange"), (5, "red")) | {"decimals": 2}),
        (f'time() - max by (node, region) (node_boot_time_seconds{n})', "Uptime", "s"),
    ], "One row per Kubernetes node. Root used includes the k3s volumes (/var/lib/rancher/k3s/storage). "
       "Root full in: time until the root filesystem is full at the rate of the last day; empty: it does not fill. "
       "Scrape time: time that Prometheus needs to read node-exporter on the host.")], h=10)
    b.row("CPU and memory")
    b.line([
        b.series("CPU busy", 8, [(cpu("node", NODE), "{{node}}")],
                 "Share of CPU time not idle.", "percentunit", defaults={"max": 1, "min": 0}),
        b.series("CPU pressure", 8, [(f"rate(node_pressure_cpu_waiting_seconds_total{n}[5m])", "{{node}}")],
                 "Share of time that some task waited for a CPU (PSI).", "percentunit"),
        b.series("Memory used", 8, [(mem("node", NODE), "{{node}}")],
                 "1 - MemAvailable / MemTotal.", "percentunit", defaults={"max": 1, "min": 0}),
    ])
    b.row("Disks")
    b.line([
        b.series("Filesystem used", 8,
                 [(f'max by (node, mountpoint) (1 - node_filesystem_avail_bytes{{{FS},{NODE}}} / node_filesystem_size_bytes{{{FS},{NODE}}})', "{{node}} {{mountpoint}}")],
                 "Used share per filesystem. Alert below 10 % free.", "percentunit", defaults={"max": 1, "min": 0}),
        b.series("Disk busy", 8,
                 [(f'rate(node_disk_io_time_seconds_total{{device=~"nvme[0-9]+n[0-9]+|sd[a-z]+|vd[a-z]+|md[0-9]+",{NODE}}}[5m])', "{{node}} {{device}}")],
                 "Share of time with I/O in flight, per device.", "percentunit"),
        b.series("I/O pressure", 8, [(f"rate(node_pressure_io_stalled_seconds_total{n}[5m])", "{{node}}")],
                 "Share of time that all tasks waited for I/O (PSI full).", "percentunit"),
    ])
    b.line([
        b.series("Disk read", 8,
                 [(f'sum by (node) (rate(node_disk_read_bytes_total{{device=~"nvme[0-9]+n[0-9]+|sd[a-z]+|vd[a-z]+",{NODE}}}[5m]))', "{{node}}")],
                 "Bytes per second from the physical disks.", "Bps"),
        b.series("Disk write", 8,
                 [(f'sum by (node) (rate(node_disk_written_bytes_total{{device=~"nvme[0-9]+n[0-9]+|sd[a-z]+|vd[a-z]+",{NODE}}}[5m]))', "{{node}}")],
                 "Bytes per second to the physical disks (RAID 1 writes each block to both).", "Bps"),
        b.series("NVMe temperature", 8,
                 [(f'max by (node, chip) (node_hwmon_temp_celsius{{chip=~".*nvme.*",{NODE}}})', "{{node}} {{chip}}")],
                 "Composite temperature of each NVMe drive.", "celsius"),
    ])
    b.row("Network")
    b.line([
        b.series("Public network", 12,
                 [(f'sum by (node) (rate(node_network_receive_bytes_total{{device=~"en.*|eth.*|bond.*",{NODE}}}[5m]))', "{{node}} in"),
                  (f'-sum by (node) (rate(node_network_transmit_bytes_total{{device=~"en.*|eth.*|bond.*",{NODE}}}[5m]))', "{{node}} out")],
                 "Uplink bytes per second. Out is below zero.", "Bps"),
        b.series("Tailscale", 12,
                 [(f'sum by (node) (rate(node_network_receive_bytes_total{{device="tailscale0",{NODE}}}[5m]))', "{{node}} in"),
                  (f'-sum by (node) (rate(node_network_transmit_bytes_total{{device="tailscale0",{NODE}}}[5m]))', "{{node}} out")],
                 "Cluster traffic (Flannel, metrics, kubectl) on tailscale0. Out is below zero.", "Bps"),
    ])
    public = 'device=~"en.*|eth.*|bond.*"'
    b.line([
        b.series("TCP retransmits", 8, [(retransmits("node", NODE), "{{node}}")],
                 "Share of TCP segments that the host sent again. Compare with the usual value of the host. "
                 "A rise shows packet loss on the path to its clients or peers.", "percentunit"),
        b.series("Scrape time", 8,
                 [(f'max by (node, job) (scrape_duration_seconds{{job=~"node|kubelet|traefik",{FILTER},{NODE}}})',
                   "{{node}} {{job}}")],
                 "Time that Prometheus needs to read each target on the host. All jobs of one host rise "
                 "together: the network path from the monitoring node is slow or loses packets. "
                 "At 10 s the scrape fails.", "s"),
        b.series("Interface errors and drops", 8,
                 [(" + ".join(f"sum by (node) (rate(node_network_{m}_total{{{public},{NODE}}}[5m]))"
                              for m in ("receive_errs", "receive_drop", "transmit_errs", "transmit_drop")), "{{node}}")],
                 "Packets per second with errors or dropped on the public interfaces. Usually 0.", "pps"),
    ])
    b.row("Containers")
    b.line([
        b.series("CPU by container", 12,
                 [(f'sum by (pod, container) (rate(container_cpu_usage_seconds_total{{container!="",{NODE}}}[5m])) > 0.01', "{{pod}} {{container}}")],
                 "CPU cores per container (above 0.01).", stack=True),
        b.series("Memory by container", 12,
                 [(f'sum by (pod, container) (container_memory_working_set_bytes{{container!="",{NODE}}}) > 50e6', "{{pod}} {{container}}")],
                 "Working set per container (above 50 MB).", "bytes", stack=True),
    ])
    b.line([
        b.series("Memory against limit", 8,
                 [(f'max by (pod, container) (container_memory_working_set_bytes{{container!="",{NODE}}} '
                   f'/ (container_spec_memory_limit_bytes{{container!="",{NODE}}} > 0)) > 0.5', "{{pod}} {{container}}")],
                 "Working set as a share of the memory limit, for containers above 50 %. At 100 % the kernel "
                 "kills the container.", "percentunit",
                 defaults={"min": 0, "max": 1, "thresholds": thresholds((None, "green"), (0.9, "red")),
                           "custom": {"thresholdsStyle": {"mode": "line"}}}),
        b.series("CPU throttling", 8,
                 [(f'sum by (pod, container) (rate(container_cpu_cfs_throttled_periods_total{{container!="",{NODE}}}[5m])) '
                   f'/ sum by (pod, container) (rate(container_cpu_cfs_periods_total{{container!="",{NODE}}}[5m])) > 0.01',
                   "{{pod}} {{container}}")],
                 "Share of CPU periods in which the CPU limit stopped the container (above 1 %). "
                 "Only containers with a CPU limit.", "percentunit"),
        b.series("Out-of-memory kills", 8,
                 [(f'sum by (pod, container) (increase(container_oom_events_total{{container!="",{NODE}}}[1h])) > 0',
                   "{{pod}} {{container}}"),
                  (f"sum by (node) (increase(node_vmstat_oom_kill{n}[1h])) > 0", "{{node}} (host)")],
                 "Kills by a container memory limit or by the host kernel in the last hour. Empty: none.",
                 "none", bars=True),
    ])
    b.row("Kubernetes")
    b.line([
        b.timeline("Node ready", 8,
                   [(f'max by (node) (kube_node_status_condition{{condition="Ready",status="true",{NODE}}}) '
                     f"and on (node) node_uname_info{n}", "{{node}}")],
                   "Kubernetes Ready condition of each node. Red: the control plane gets no heartbeat "
                   "from the kubelet, for example on a network fault.", h=7),
        b.timeline("Node targets up", 8,
                   [(f'min by (node) (up{{job=~"node|kubelet|traefik",{FILTER},{NODE}}})', "{{node}}")],
                   "Red: Prometheus cannot read node-exporter, the kubelet or Traefik on the host.",
                   h=7, mappings=UP),
        b.table("Pods terminating or pending", 8, 7, ["namespace", "pod"], [
            ("time() - max by (namespace, pod) (kube_pod_deletion_timestamp)", "Terminating for", "s",
             pct((None, "green"), (120, "orange"), (600, "red")) | {"decimals": 0}),
            ('(time() - max by (namespace, pod) (kube_pod_created)) and on (namespace, pod) '
             'max by (namespace, pod) (kube_pod_status_phase{phase="Pending"}) == 1', "Pending for", "s",
             pct((None, "green"), (120, "orange"), (600, "red")) | {"decimals": 0}),
        ], "Pods that Kubernetes deletes or cannot start, and for how long. A pod that stays here is stuck: "
           "its node does not answer, or it cannot get a volume or an image. Empty: none."),
    ], h=7)
    b.line([
        b.table("Pods not ready", 12, 7, ["namespace", "pod"], [
            ('max by (namespace, pod) (kube_pod_status_ready{condition="true"}) == 0 '
             'and on (namespace, pod) max by (namespace, pod) (kube_pod_status_phase{phase=~"Running|Pending"}) == 1',
             "Ready", "none", {"mappings": READY, "custom": {"cellOptions": {"type": "color-background"}}}),
        ], "Running or pending pods that are not ready. Empty: all pods are ready."),
        b.series("Container restarts", 12,
                 [("sum by (namespace, pod) (increase(kube_pod_container_status_restarts_total[1h])) > 0", "{{namespace}}/{{pod}}")],
                 "Restarts in the last hour.", "none", bars=True, h=7),
    ], h=7)
    b.line([
        b.table("Last termination reason", 12, 6, ["namespace", "pod", "container", "reason"], [
            ("max by (namespace, pod, container, reason) (kube_pod_container_status_last_terminated_reason) == 1", "Count", "none"),
        ], "Why each restarted container stopped last time (for example OOMKilled)."),
        b.table("Workloads", 12, 6, ["namespace", "kind", "name"], [
            ('max by (namespace, kind, name) (label_replace(label_replace(kube_statefulset_status_replicas_ready, "kind", "StatefulSet", "", ""), "name", "$1", "statefulset", "(.*)") '
             'or label_replace(label_replace(kube_daemonset_status_number_ready, "kind", "DaemonSet", "", ""), "name", "$1", "daemonset", "(.*)") '
             'or label_replace(label_replace(kube_deployment_status_replicas_available, "kind", "Deployment", "", ""), "name", "$1", "deployment", "(.*)"))',
             "Ready", "none"),
            ('max by (namespace, kind, name) (label_replace(label_replace(kube_statefulset_replicas, "kind", "StatefulSet", "", ""), "name", "$1", "statefulset", "(.*)") '
             'or label_replace(label_replace(kube_daemonset_status_desired_number_scheduled, "kind", "DaemonSet", "", ""), "name", "$1", "daemonset", "(.*)") '
             'or label_replace(label_replace(kube_deployment_spec_replicas, "kind", "Deployment", "", ""), "name", "$1", "deployment", "(.*)"))',
             "Wanted", "none"),
        ], "Ready and wanted replicas per workload.", sort="namespace"),
    ], h=6)
    return b


def main(directory):
    Path(directory).mkdir(parents=True, exist_ok=True)
    boards = [overview(), traffic(), zakura(), ztreamer(), pir(), hosts()]
    assert [b.key for b in boards] == [k for k, *_ in BOARDS]
    for b in boards:
        b.write(directory)


if __name__ == "__main__":
    main(sys.argv[1])
