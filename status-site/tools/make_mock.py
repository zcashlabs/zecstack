#!/usr/bin/env python3
"""Make sample data for the page. The output has "mock": true and the page says so.

Usage (from status-site/):
    python3 tools/make_mock.py            # site/data/ (all fine) and site/data/mock-incident/
"""
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "collector" / "endpoints.json").read_text())
NOW = datetime(2026, 11, 19, 12, 0, 20, tzinfo=timezone.utc)
TIP = 3589490
LATENCY = {"rpc": (104, 7), "na": (331, 96), "eu": (109, 8), "ap": (466, 190), "usw": (430, 172),
           "use": (334, 97), "sa": (470, 199), "lon": (120, 21), "de": (105, 7), "sg": (465, 191), "jp": (580, 246)}
ROUTED = {"rpc": "de", "na": "use", "eu": "de", "ap": "sg"}
HASH = "0000000000a41c3e7d0f6b1e0c2f5a9d8e7b6c5d4e3f2a1b0c9d8e7f6a5b4c3d"


def ts(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def status(scenario):
    bad = {} if scenario == "ok" else {
        "sa": ("failover", "Local server is not ready. A different region answers.", 503, 0),
        "usw": ("down", "No answer to wallet requests", 0, None),
        "jp": ("degraded", "7 blocks behind", 200, 7),
    }
    eps = []
    for e in CFG["endpoints"]:
        st, reason, health, lag = bad.get(e["id"], ("operational", "Serving", 200, 0))
        connect, latency = LATENCY[e["id"]]
        row = dict(e, status=st, reason=reason, health_http_status=health, grpc_ok=st != "down")
        if st == "down":
            row.update(error="dial tcp: i/o timeout", height=None, behind_best=None, behind_network=None, connect_ms=None, latency_ms=None)
        else:
            row.update(height=TIP - lag, hash=HASH, behind_best=lag, behind_network=lag, connect_ms=connect, latency_ms=latency,
                       version="0.1.0", vendor="Ztreamer", node="/Zakura:1.8.9/")
            if e["kind"] != "region":
                row["routed_to"] = ROUTED[e["id"]]
        row["checked_at"] = ts(NOW - timedelta(seconds=2))
        eps.append(row)
    products = []
    for i, p in enumerate(CFG["pir"]["products"]):
        lag = 2 if p["id"] == "receiver" else 0
        row = dict(id=p["id"], label=p["label"], description=p["description"], status="operational", reason="Ready", ready=True,
                   http_status=200, height=TIP - lag, behind_network=lag, latency_ms=[112, 8, 7, 6, 12][i], checked_at=ts(NOW - timedelta(seconds=1)))
        if scenario != "ok" and p["id"] == "receiver":
            row.update(status="down", reason="Not ready", ready=False, http_status=503, height=None, behind_network=None, latency_ms=None)
        products.append(row)
    regions = [e for e in eps if e["kind"] == "region"]
    serving = sum(e["grpc_ok"] for e in regions)
    return {
        "schema": "fastz-status/1", "generated_at": ts(NOW), "interval_seconds": CFG["interval_seconds"], "mock": True,
        "probe": {"name": "sample", "location": "Frankfurt"},
        "overall": {"status": "operational" if scenario == "ok" else "partial_outage", "regions_total": len(regions),
                    "regions_serving": serving, "regions_local": sum(e["status"] in ("operational", "degraded") for e in regions)},
        "network": {"chain": "main", "best_height": TIP, "reference_height": TIP,
                    "references": [{"name": r["id"], "ok": True, "height": TIP - i, "latency_ms": 410 + 90 * i} for i, r in enumerate(CFG["references"])]},
        "endpoints": eps,
        "pir": {"status": "operational" if scenario == "ok" else "degraded", "host": CFG["pir"]["host"], "served_from": CFG["pir"]["served_from"], "products": products},
    }


def incident(key, name, kind, start, minutes, reason, manual=None):
    at = NOW - start
    done = None if minutes is None else ts(at + timedelta(minutes=minutes))
    titles = {"outage": f"{name} did not answer", "failover": f"{name} answered from a backup region", "degraded": f"{name} was degraded"}
    inc = {"id": f"auto-{key}-{at:%Y%m%dT%H%M%SZ}", "auto": True, "kind": kind, "severity": "major" if kind == "outage" else "minor",
           "title": titles.get(kind, name), "affected": [key], "started_at": ts(at), "resolved_at": done, "updates": [{"at": ts(at), "text": reason}]}
    if done:
        inc["updates"].append({"at": done, "text": "Back to normal."})
    if manual:
        inc.update(manual)
    return inc


def history(scenario):
    rnd = random.Random(7)
    days = CFG["history_days"]
    keys = [e["id"] for e in CFG["endpoints"]] + ["pir." + p["id"] for p in CFG["pir"]["products"]]
    per_day = 86400 // CFG["interval_seconds"]
    # (key, days ago, checks down, checks degraded)
    events = [("jp", 31, 9, 0), ("ap", 31, 2, 0), ("sa", 12, 0, 23), ("usw", 58, 96, 0), ("na", 58, 0, 96), ("pir.receiver", 3, 0, 41),
              ("lon", 44, 0, 180), ("de", 5, 0, 12), ("pir.enhance", 71, 31, 0), ("sg", 77, 3, 14)]
    if scenario != "ok":
        events += [("usw", 0, 11, 0), ("sa", 0, 0, 26), ("jp", 0, 0, 6), ("pir.receiver", 0, 14, 0)]
    up = {}
    for key in keys:
        rows = []
        for ago in range(days - 1, -1, -1):
            date = (NOW - timedelta(days=ago)).strftime("%Y-%m-%d")
            checks = per_day if ago else NOW.hour * 60 + NOW.minute + 1
            down = deg = 0
            if key not in ("rpc", "eu") and rnd.random() < 0.012:
                deg = rnd.randint(1, 4)
            for k, a, d, g in events:
                if k == key and a == ago:
                    down, deg = d, g
            rows.append({"date": date, "checks": checks, "up": checks - down, "degraded": deg})
        up[key] = rows[4:] if key == "sa" else rows  # one region is newer: no data for its first days
    incidents = [
        incident("pir.receiver", "PIR: Receiver", "degraded", timedelta(days=3, hours=4), 41, "27 blocks behind."),
        incident("de", "de.fastz.cash", "failover", timedelta(days=5, hours=2), 12, "Planned server update. A different region answered during the restart.",
                 {"id": "2026-11-14-update", "auto": False, "kind": "maintenance", "severity": "maintenance", "title": "Server update in Frankfurt"}),
        incident("sa", "sa.fastz.cash", "failover", timedelta(days=12, hours=7), 23, "Local server is not ready. A different region answers."),
        incident("jp", "jp.fastz.cash", "outage", timedelta(days=31, hours=9), 9, "No answer to wallet requests."),
        incident("lon", "lon.fastz.cash", "failover", timedelta(days=44, hours=1), 180, "Local server is not ready. A different region answers."),
        incident("usw", "usw.fastz.cash", "outage", timedelta(days=58, hours=15), 96, "No answer to wallet requests."),
        incident("pir.enhance", "PIR: Enhance", "outage", timedelta(days=71, hours=3), 31, "Not ready."),
        incident("sg", "sg.fastz.cash", "failover", timedelta(days=77, hours=11), 17, "Local server is not ready. A different region answers."),
    ]
    state = {k: {"bad": 0} for k in keys}
    if scenario != "ok":
        live = [incident("usw", "usw.fastz.cash", "outage", timedelta(minutes=11), None, "No answer to wallet requests."),
                incident("sa", "sa.fastz.cash", "failover", timedelta(minutes=26), None, "Local server is not ready. A different region answers."),
                incident("pir.receiver", "PIR: Receiver", "outage", timedelta(minutes=14), None, "Not ready."),
                incident("jp", "jp.fastz.cash", "degraded", timedelta(minutes=6), None, "7 blocks behind.")]
        for inc in live:
            state[inc["affected"][0]] = {"bad": 6, "bad_since": inc["started_at"], "incident": inc["id"]}
        incidents = live + incidents
    incidents.sort(key=lambda i: i["started_at"], reverse=True)
    return {"schema": "fastz-status-history/1", "generated_at": ts(NOW), "mock": True, "days": days, "uptime": up, "incidents": incidents, "state": state}


def main():
    for scenario, out in (("ok", ROOT / "site" / "data" / "mock"), ("incident", ROOT / "site" / "data" / "mock-incident")):
        out.mkdir(parents=True, exist_ok=True)
        (out / "status.json").write_text(json.dumps(status(scenario), indent=2, ensure_ascii=False) + "\n")
        (out / "history.json").write_text(json.dumps(history(scenario), separators=(",", ":"), ensure_ascii=False) + "\n")
        print("wrote", out)


if __name__ == "__main__":
    main()
