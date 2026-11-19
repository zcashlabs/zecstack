#!/usr/bin/env python3
"""Make site/assets/map.js: a dotted world map from Natural Earth land (public domain).

Input: land-110m.json from the npm package world-atlas (TopoJSON).
Usage: make_map.py land-110m.json > ../site/assets/map.js
The page uses the same projection constants to put the region markers.
"""
import json
import sys

LON0, LON1, LAT0, LAT1 = -140.0, 160.0, -44.0, 68.0   # crop: all regions, no empty oceans
STEP = 2.0                                             # degrees between dots
SCALE = 3                                              # units per degree: 900 x 336 viewBox


def rings(topo):
    sx, sy = topo["transform"]["scale"]
    tx, ty = topo["transform"]["translate"]
    arcs = []
    for arc in topo["arcs"]:
        x = y = 0
        pts = []
        for dx, dy in arc:
            x, y = x + dx, y + dy
            pts.append((x * sx + tx, y * sy + ty))
        arcs.append(pts)
    out = []
    for geom in topo["objects"]["land"]["geometries"]:
        polys = geom["arcs"] if geom["type"] == "MultiPolygon" else [geom["arcs"]]
        for poly in polys:
            for ring in poly:
                pts = []
                for i in ring:
                    pts += arcs[i] if i >= 0 else arcs[~i][::-1]
                out.append(pts)
    return out


def inside(lon, lat, ring):
    hit = False
    j = len(ring) - 1
    for i in range(len(ring)):
        (xi, yi), (xj, yj) = ring[i], ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            hit = not hit
        j = i
    return hit


def main():
    land = rings(json.load(open(sys.argv[1])))
    boxes = [(min(p[0] for p in r), max(p[0] for p in r), min(p[1] for p in r), max(p[1] for p in r)) for r in land]
    # One path command per run of dots. The page strokes the path with round
    # caps and the dash pattern "0 <pitch>": each dash is one dot.
    pitch = round(STEP * SCALE)
    d = []
    lat = LAT1 - STEP / 2
    while lat > LAT0:
        lon = LON0 + STEP / 2
        run = None
        while True:
            # Even-odd over all rings: holes (for example the Caspian Sea) stay empty.
            on = lon < LON1 and sum(1 for r, b in zip(land, boxes) if b[0] <= lon <= b[1] and b[2] <= lat <= b[3] and inside(lon, lat, r)) % 2
            if on and run is None:
                run = [round((lon - LON0) * SCALE), 0]
            elif on:
                run[1] += 1
            elif run:
                d.append("M%d %dh%d" % (run[0], round((LAT1 - lat) * SCALE), run[1] * pitch + 1))
                run = None
            if lon >= LON1:
                break
            lon += STEP
        lat -= STEP
    w, h = (LON1 - LON0) * SCALE, (LAT1 - LAT0) * SCALE
    print("// Made by tools/make_map.py from Natural Earth land (public domain). Do not edit.")
    print("window.FASTZ_MAP=" + json.dumps({
        "lon0": LON0, "lat1": LAT1, "scale": round(SCALE, 4), "width": round(w), "height": round(h),
        "pitch": pitch, "d": "".join(d)}, separators=(",", ":")) + ";")


if __name__ == "__main__":
    main()
