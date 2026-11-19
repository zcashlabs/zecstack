// Makes site/assets/map.js: the base map (sphere, 10-degree graticule, land) as SVG path data.
// Same construction as the wallet-bench geo report: d3 geoEqualEarth, fitExtent to the Sphere,
// world-atlas land-110m (Natural Earth, public domain). The page loads no library: it draws
// these paths and puts the region markers with its own Equal Earth formula and the scale and
// translate that this script records.
//
// Usage (packages in a directory of your choice, not in this repo):
//   npm install --prefix /tmp/mapgen d3-geo@3 topojson-client@3 world-atlas@2.0.2
//   NODE_PATH=/tmp/mapgen/node_modules node tools/make_map.mjs > site/assets/map.js
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";

const require = createRequire((process.env.NODE_PATH || ".").split(":")[0] + "/");
const { geoEqualEarth, geoPath, geoGraticule10 } = require("d3-geo");
const { feature } = require("topojson-client");
const topo = JSON.parse(readFileSync(require.resolve("world-atlas/land-110m.json"), "utf8"));

const W = 1100, H = 560, PAD = 8;
const proj = geoEqualEarth().fitExtent([[PAD, PAD], [W - PAD, H - PAD]], { type: "Sphere" });
const path = geoPath(proj);

// Round to `digits` decimals and write relative coordinates: a third of the size of d3's string.
function compact(d, digits) {
  const f = 10 ** digits, out = [];
  for (const ring of d.split("M").slice(1)) {
    const closed = ring.endsWith("Z");
    const pts = ring.replace("Z", "").split("L").map((p) => p.split(",").map((v) => Math.round(+v * f)));
    let [x, y] = pts[0], s = `M${x / f},${y / f}`, n = 0;
    for (const [px, py] of pts.slice(1)) {
      if (px === x && py === y) continue;
      const dx = (px - x) / f, dy = (py - y) / f;
      s += `l${dx}${dy < 0 ? "" : ","}${dy}`;
      [x, y] = [px, py];
      n++;
    }
    if (n >= (closed ? 2 : 1)) out.push(s + (closed ? "z" : ""));
  }
  return out.join("");
}

const [tx, ty] = proj.translate();
const map = {
  width: W, height: H,
  scale: +proj.scale().toFixed(4), tx: +tx.toFixed(3), ty: +ty.toFixed(3),
  sphere: compact(path({ type: "Sphere" }), 1),
  graticule: compact(path(geoGraticule10()), 0),
  land: compact(path(feature(topo, topo.objects.land)), 0),
};
console.log("// Made by tools/make_map.mjs (d3 geoEqualEarth, Natural Earth land 110m). Do not edit.");
console.log(`window.FASTZ_MAP=${JSON.stringify(map)};`);
