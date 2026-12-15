// fastz.cash status page. Reads data/status.json and data/history.json; no framework.
// Schema: ../schema/status.schema.json and ../schema/history.schema.json.
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (n) => (n == null ? "—" : Number(n).toLocaleString("en-US"));
  const plural = (n, w) => `${num(n)} ${w}${n === 1 ? "" : "s"}`;

  // The default is the live data of the collector. ?data=data/mock-incident shows sample data.
  const dir = (() => {
    const d = new URLSearchParams(location.search).get("data");
    return d && /^[a-z0-9][a-z0-9_\-/]*$/i.test(d) ? d.replace(/\/+$/, "") : "data";
  })();

  const S = { lwd: [], status: null, history: null, error: "", loads: 0, mine: {}, mineRows: null, mineBusy: false, stale: false };
  const small = matchMedia("(max-width:760px)");

  const WORD = { operational: "Operational", failover: "Failover", degraded: "Degraded", down: "Down", unknown: "Unknown" };
  const word = (s) => WORD[s] || WORD.unknown;
  const icon = (s) => `<svg class="c-${esc(s)}" aria-hidden="true"><use href="#i-${WORD[s] ? s : "unknown"}"/></svg>`;
  const st = (s) => `<span class="st">${icon(s)}${word(s)}</span>`;

  // ---- Time ----
  const secs = (iso) => Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
  const ago = (s) => (s < 90 ? `${s} s` : s < 5400 ? `${Math.round(s / 60)} min` : s < 172800 ? `${Math.round(s / 3600)} h` : `${Math.round(s / 86400)} d`);
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const day = (d) => `${MONTHS[+d.slice(5, 7) - 1]} ${+d.slice(8, 10)}`;
  const utc = (iso) => `${day(iso)}, ${new Date(iso).toISOString().slice(11, 16)} UTC`;
  const span = (s) => (s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`);

  // ---- Verdict ----
  function issues(s) {
    const regions = s.endpoints.filter((e) => e.kind === "region" && e.status !== "operational");
    const shared = s.endpoints.filter((e) => e.kind !== "region" && e.status !== "operational");
    const pir = s.pir.products.filter((p) => p.status !== "operational").map((p) => ({ label: `Private queries, ${p.label}`, reason: p.reason, status: p.status }));
    return { regions, all: [...shared.filter((e) => e.status === "down"), ...regions, ...shared.filter((e) => e.status !== "down"), ...pir] };
  }

  function chain(s) {
    const n = s.network;
    if (n.best_height == null) return "";
    if (n.reference_height == null) return ` Latest block ${num(n.best_height)}.`;
    const lag = Math.max(0, n.reference_height - n.best_height);
    return ` Latest block ${num(n.best_height)}, ${lag ? `${plural(lag, "block")} behind the Zcash network` : "in step with the Zcash network"}.`;
  }

  function verdict(s) {
    const o = s.overall, is = issues(s);
    const global = s.endpoints.find((e) => e.kind === "global");
    if (S.stale) {
      return ["stale", "Status data is old", `The last check was ${ago(secs(s.generated_at))} ago. The data on this page can be wrong. Use “Check from my connection” below for a live test.`, []];
    }
    if (o.status === "operational") {
      return ["operational", "All systems operational", `All ${o.regions_total} regions answer wallet requests.${chain(s)}`, []];
    }
    if (o.status === "degraded") {
      const onlyFailover = is.all.length && is.all.every((e) => e.status === "failover");
      const n = is.regions.length;
      const title = onlyFailover && n ? `Wallets work. ${n === 1 ? `${is.regions[0].label} is` : `${n} regions are`} on failover.` : "Wallets work, with some problems.";
      const lead = onlyFailover ? "A different region answers for it. You do not have to change your wallet settings." : `The servers answer wallet requests, but not all is normal.${chain(s)}`;
      return ["degraded", title, lead, is.all];
    }
    const hint = global && global.status !== "down" ? ` The global name ${global.host} still answers.` : " Use a region name that is serving.";
    const dead = o.regions_total - o.regions_serving;
    const lead = dead ? `${dead} of ${plural(o.regions_total, "region")} ${dead === 1 ? "does" : "do"} not answer.` : "Some services do not answer.";
    return [o.status, o.status === "major_outage" ? "Major outage" : "Partial outage", lead + hint, is.all];
  }

  function renderTop() {
    const s = S.status, [cls, title, detail, items] = verdict(s);
    const h = $("verdict");
    h.className = `s-${cls}`;
    h.textContent = title;
    $("verdict-detail").textContent = detail;
    $("verdict-list").innerHTML = items.slice(0, 6).map((e) => `<li>${icon(e.status)}<span><b>${esc(e.label)}</b><span class="sr">, ${word(e.status)}</span> ${esc(e.reason.replace(/\.$/, ""))}</span></li>`).join("") +
      (items.length > 6 ? `<li><span></span><span>And ${items.length - 6} more: see the table.</span></li>` : "");
    renderMap();
  }

  // ---- Map ----
  // Equal Earth forward projection (Šavrič, Patterson, Jenny 2018), as d3.geoEqualEarth.
  // tools/make_map.mjs recorded the scale and translate of the base map.
  function project(M, lon, lat) {
    const R = Math.PI / 180, m = Math.sqrt(3) / 2, l = Math.asin(m * Math.sin(lat * R)), l2 = l * l, l6 = l2 * l2 * l2;
    const x = (lon * R * Math.cos(l)) / (m * (1.340264 - 3 * 0.081106 * l2 + l6 * (7 * 0.000893 + 9 * 0.003796 * l2)));
    const y = l * (1.340264 - 0.081106 * l2 + l6 * (0.000893 + 0.003796 * l2));
    return [M.tx + M.scale * x, M.ty - M.scale * y];
  }

  function pinText(e) {
    const lines = [`${e.label}, ${e.host}`, word(e.status) + (e.status === "operational" ? "" : `: ${e.reason}`)];
    if (e.height != null) lines.push(`Block ${num(e.height)}${e.behind_network ? `, ${plural(e.behind_network, "block")} behind` : ""}`);
    if (e.latency_ms != null) lines.push(`Round trip ${num(e.latency_ms)} ms from the probe`);
    return lines;
  }

  // Great-circle arc between two places, as projected points. The path breaks where it crosses the 180° meridian.
  function arc(M, a, b, n) {
    const R = Math.PI / 180, v = (p) => [Math.cos(p.lat * R) * Math.cos(p.lon * R), Math.cos(p.lat * R) * Math.sin(p.lon * R), Math.sin(p.lat * R)];
    const A = v(a), B = v(b), w = Math.acos(Math.max(-1, Math.min(1, A[0] * B[0] + A[1] * B[1] + A[2] * B[2])));
    if (w < 1e-6) return "";
    let d = "", last = null;
    for (let i = 0; i <= n; i++) {
      const f = i / n, ka = Math.sin((1 - f) * w) / Math.sin(w), kb = Math.sin(f * w) / Math.sin(w);
      const x = ka * A[0] + kb * B[0], y = ka * A[1] + kb * B[1], z = ka * A[2] + kb * B[2];
      const lon = Math.atan2(y, x) / R, lat = Math.atan2(z, Math.hypot(x, y)) / R, [px, py] = project(M, lon, lat);
      d += `${last === null || Math.abs(lon - last) > 180 ? "M" : "L"}${px.toFixed(1)},${py.toFixed(1)}`;
      last = lon;
    }
    return d;
  }
  const km = (a, b) => { const R = Math.PI / 180, h = Math.sin(((b.lat - a.lat) * R) / 2) ** 2 + Math.cos(a.lat * R) * Math.cos(b.lat * R) * Math.sin(((b.lon - a.lon) * R) / 2) ** 2; return 12742 * Math.asin(Math.sqrt(h)); };

  // Lines on the map: the shortest network that joins all regions (minimum spanning tree by distance),
  // and each lwd node to its nearest region. They show geography, not measured routes.
  function links(regions, nodes) {
    const out = [], done = [regions[0]], todo = regions.slice(1);
    while (todo.length) {
      let best = null;
      for (const a of done) for (const b of todo) { const d = km(a, b); if (!best || d < best.d) best = { a, b, d }; }
      out.push({ a: best.a, b: best.b, cls: "arc" });
      done.push(best.b); todo.splice(todo.indexOf(best.b), 1);
    }
    for (const n of nodes) {
      const near = regions.slice().sort((x, y) => km(n, x) - km(n, y))[0];
      if (near && km(n, near) > 50) out.push({ a: n, b: near, cls: "arc faint" });
    }
    return out;
  }

  function renderMap() {
    const M = window.FASTZ_MAP, s = S.status, box = $("map");
    if (!M || !s) return;
    hideCard();
    const sm = small.matches, q = sm ? 18 : 9; // side of the marker square, in map units
    const regions = s.endpoints.filter((e) => e.kind === "region" && e.lat != null && e.lon != null);
    const nodes = S.lwd.filter((n) => n.lat != null && n.lon != null);
    const pins = regions.map((e) => { const [x, y] = project(M, e.lon, e.lat); return { e, x, y }; });
    const sq = (cls) => `<rect class="${cls}" x="${-q / 2}" y="${-q / 2}" width="${q}" height="${q}"/>`;
    // lwd nodes: static list from config.json. A square that is on a region marker moves off it.
    const gap = q + (sm ? 5 : 3), spots = [];
    const lwd = nodes.map((n) => {
      let [x, y] = project(M, n.lon, n.lat);
      for (let pass = 0; pass < 2; pass++) {
        for (const p of pins) {
          const dx = x - p.x, dy = y - p.y, d = Math.hypot(dx, dy);
          if (d >= gap) continue;
          if (d < 1) x = p.x - gap; else { x = p.x + (dx / d) * gap; y = p.y + (dy / d) * gap; }
        }
      }
      spots.push({ x, y });
      // The name is on the right; above on small screens and when a region marker is near on the right; below when one is directly above.
      const under = sm && pins.some((p) => Math.abs(p.x - x) < 45 && p.y < y && y - p.y < 50);
      const above = sm || pins.some((p) => p.x > x && p.x - x < 60 && Math.abs(p.y - y) < 20);
      return `<g class="lwd" tabindex="0" role="img" data-lwd="${esc(n.id)}" data-k="lwd-${esc(n.id)}" aria-label="${esc(`${n.name}, ${n.city}, lwd node`)}" transform="translate(${x.toFixed(1)} ${y.toFixed(1)})">
        ${sq("sq")}${above ? `<text y="${under ? q / 2 + (sm ? 24 : 13) : -(q / 2 + (sm ? 8 : 5))}" text-anchor="middle">` : `<text x="${q / 2 + 5}" y="3.5">`}${esc(n.name)}</text></g>`;
    }).join("");

    // Greedy 2D label placement: avoids overlap with all pins and other labels, using short leader ticks only when displaced.
    const cw = sm ? 16.5 : 7.8, lh = sm ? 27 : 13.5, pad = sm ? 3 : 2.5, ty = sm ? 9 : 4;
    const vx0 = sm ? 155 : 10, vx1 = sm ? 1015 : M.width - 10, vy0 = sm ? 35 : 10, vy1 = sm ? 445 : M.height - 10;
    const pinBoxes = [...pins, ...spots].map((o) => ({ x0: o.x - q / 2 - 2, y0: o.y - q / 2 - 2, x1: o.x + q / 2 + 2, y1: o.y + q / 2 + 2 }));
    const taken = [...pinBoxes];
    const hitArea = (a, b) => Math.max(0, Math.min(a.x1, b.x1) - Math.max(a.x0, b.x0)) * Math.max(0, Math.min(a.y1, b.y1) - Math.max(a.y0, b.y0));
    const order = pins.map((p, i) => ({
      p, i,
      crowd: pins.reduce((c, o) => c + (o !== p && Math.hypot(o.x - p.x, o.y - p.y) < (sm ? 90 : 55) ? 1 : 0), 0),
    })).sort((a, b) => b.crowd - a.crowd || a.p.y - b.p.y || a.p.x - b.p.x);

    const placed = new Array(pins.length);
    for (const { p, i } of order) {
      const bad = p.e.status !== "operational";
      const sign = p.e.status === "down" ? "×" : "!";
      const base = sm ? p.e.id : p.e.label.split(",")[0];
      const suffix = bad ? ` ${sm ? sign : `· ${word(p.e.status).toLowerCase()}`}` : "";
      const w = (base.length + suffix.length) * cw;
      const g0 = q / 2 + (bad ? (sm ? 14 : 9) : (sm ? 8 : 5));
      const cands = [
        [g0, 0, "start"], [-g0, 0, "end"],
        [0, -(g0 + lh * 0.45), "middle"], [0, g0 + lh * 0.55, "middle"],
        [g0, -(g0 + lh * 0.35), "start"], [g0, g0 + lh * 0.45, "start"],
        [-g0, -(g0 + lh * 0.35), "end"], [-g0, g0 + lh * 0.45, "end"],
      ];
      for (const r of (sm ? [36, 62, 92] : [20, 34, 50, 68])) {
        for (let k = 0; k < 12; k++) {
          const ang = (k * Math.PI) / 6;
          const dx = Math.cos(ang) * r, dy = Math.sin(ang) * r;
          const anchor = dx > r * 0.25 ? "start" : dx < -r * 0.25 ? "end" : "middle";
          cands.push([dx, dy, anchor]);
        }
      }
      let best = null;
      for (const [dx, dy, anchor] of cands) {
        const lx = p.x + dx, ly = p.y + dy;
        const x0 = anchor === "start" ? lx : anchor === "end" ? lx - w : lx - w / 2;
        const b = { x0: x0 - pad, y0: ly - lh * 0.58 - pad, x1: x0 + w + pad, y1: ly + lh * 0.42 + pad };
        let cost = 0;
        if (b.x0 < vx0 || b.x1 > vx1 || b.y0 < vy0 || b.y1 > vy1) cost += 50000;
        for (const o of taken) cost += hitArea(b, o) * 10;
        cost += Math.hypot(dx, dy) * 0.25;
        if (!best || cost < best.cost) best = { dx, dy, anchor, b, cost };
        if (cost < (sm ? 25 : 20)) break;
      }
      taken.push(best.b);
      placed[i] = { dx: best.dx, dy: best.dy, anchor: best.anchor, bad, sign, base };
    }

    const g = pins.map((p, i) => {
      const pl = placed[i], bad = pl.bad;
      const label = esc(pl.base) + (bad ? ` <tspan class="w">${pl.sign && sm ? pl.sign : `· ${word(p.e.status).toLowerCase()}`}</tspan>` : "");
      const dist = Math.hypot(pl.dx, pl.dy);
      let lead = "";
      if (dist > q / 2 + (sm ? 24 : 11)) {
        const ux = pl.dx / dist, uy = pl.dy / dist;
        const sx = ux * (q / 2 + 2), sy = uy * (q / 2 + 2);
        const ex = pl.dx - ux * (sm ? 8 : 4), ey = pl.dy - uy * (sm ? 8 : 4);
        lead = `<line class="lead" x1="${sx.toFixed(1)}" y1="${sy.toFixed(1)}" x2="${ex.toFixed(1)}" y2="${ey.toFixed(1)}"/>`;
      }
      return `<a class="pin c-${esc(p.e.status)}" href="#r-${esc(p.e.id)}" data-pin="${esc(p.e.id)}" data-k="pin-${esc(p.e.id)}" aria-label="${esc(pinText(p.e).join(". "))}" transform="translate(${p.x.toFixed(1)} ${p.y.toFixed(1)})">
        ${lead}${bad ? `<rect class="ring" x="${-q / 2 - 4}" y="${-q / 2 - 4}" width="${q + 8}" height="${q + 8}"/>` : ""}${sq("sq")}
        <text x="${pl.dx.toFixed(1)}" y="${(pl.dy + ty).toFixed(1)}" text-anchor="${pl.anchor}">${label}</text></a>`;
    }).join("");
    const arcs = regions.length > 1 ? links(regions, nodes).map((l) => `<path class="${l.cls}" d="${arc(M, l.a, l.b, 40)}"/>`).join("") : "";
    // Small screens: no Pacific margins and no Antarctica, for larger markers.
    const view = sm ? "150 30 870 420" : `0 0 ${M.width} ${M.height}`;
    box.className = `map${sm ? " small" : ""}`;
    box.innerHTML = `<svg viewBox="${view}" role="group" aria-label="World map of the regions. Each green marker links to its row in the table.">
      <path class="m-sphere" d="${M.sphere}"/><path class="m-grat" d="${M.graticule}"/><path class="m-land" d="${M.land}"/><g aria-hidden="true">${arcs}</g>${lwd}${g}</svg>`;
  }

  // ---- Marker card ----
  let cardFor = null;
  function cardHTML(el) {
    const s = S.status, H = S.history;
    if (el.dataset.lwd) {
      const n = S.lwd.find((x) => x.id === el.dataset.lwd);
      return n ? `<p class="c-head"><b>${esc(n.name)}</b></p><p class="c-dim">${esc(n.city)} · lwd node</p>` : "";
    }
    const e = s.endpoints.find((x) => x.id === el.dataset.pin);
    if (!e) return "";
    const rows = [];
    if (e.status !== "operational") rows.push(`<p class="c-dim">${esc(e.reason)}</p>`);
    if (e.inside && e.inside.serving_for && e.inside.serving_for.length) {
      rows.push(`<p class="c-dim">Answering for: ${e.inside.serving_for.map((id) => esc((s.endpoints.find((x) => x.id === id) || { label: id }).label)).join(", ")}</p>`);
    }
    const lag = e.behind_network == null ? e.behind_best : e.behind_network;
    const facts = `<dl><div><dt>Block</dt><dd>${num(e.height)}${e.height == null ? "" : `<small>${lag ? `${num(lag)} behind` : "in step"}</small>`}</dd></div>
      <div><dt>Round trip, probe</dt><dd>${e.latency_ms == null ? "—" : `${num(e.latency_ms)} ms`}</dd></div></dl>`;
    // Last 14 days from history. A day without checks shows as no data.
    let strip = "";
    if (H) {
      const end = Date.parse(H.generated_at.slice(0, 10) + "T00:00:00Z"), all = H.uptime[e.id] || [];
      const byDate = Object.fromEntries(all.map((d) => [d.date, d]));
      const last = Array.from({ length: 14 }, (_, i) => byDate[new Date(end - (13 - i) * 864e5).toISOString().slice(0, 10)]);
      const have = last.filter((d) => d && d.checks), p = pct(have);
      strip = `<div class="c-up"><div class="bars">${last.map((d) => `<i class="${dayInfo(d, s.interval_seconds).cls}"></i>`).join("")}</div>
        <p class="c-dim">${p == null ? "No uptime data yet" : `${p}% up · last 14 days, ${have.length} with data`}</p></div>`;
    }
    return `<p class="c-head"><b>${esc(e.label)}</b>${st(e.status)}</p>
      <p class="c-host"><code>${esc(addr(e))}</code>${copyBtn(e, "card-copy")}</p>${rows.join("")}${facts}${strip}`;
  }

  function showCard(el) {
    const card = $("card"), html = cardHTML(el);
    if (!html) return;
    clearTimeout(cardTimer);
    if (cardFor !== el) card.innerHTML = html;
    cardFor = el;
    card.hidden = false;
    const r = el.querySelector(".sq").getBoundingClientRect(), w = card.offsetWidth, h = card.offsetHeight, vw = document.documentElement.clientWidth;
    const below = r.top - h - 10 < 0;
    card.style.left = `${Math.max(8, Math.min(vw - w - 8, r.left + r.width / 2 - w / 2)) + scrollX}px`;
    card.style.top = `${(below ? r.bottom + 10 : r.top - h - 10) + scrollY}px`;
  }
  let cardTimer = 0;
  function hideCard() { clearTimeout(cardTimer); cardFor = null; const c = $("card"); if (c) c.hidden = true; }
  const hideCardSoon = () => { clearTimeout(cardTimer); cardTimer = setTimeout(() => { if (!$("card").matches(":hover") && !$("card").querySelector(":focus-visible")) hideCard(); }, 180); };

  function showTip(anchor, text) {
    const tip = $("tip"), r = anchor.getBoundingClientRect();
    tip.textContent = text;
    tip.hidden = false;
    const w = tip.offsetWidth;
    tip.style.left = `${Math.max(8, Math.min(document.documentElement.clientWidth - w - 8, r.left + r.width / 2 - w / 2)) + scrollX}px`;
    tip.style.top = `${r.top + scrollY - tip.offsetHeight - 8}px`;
  }
  const hideTip = () => { $("tip").hidden = true; };

  // ---- Server for your wallet ----
  const addr = (e) => `${e.host}:${e.port || 443}`;
  const copyBtn = (e, cls) => `<button type="button" class="copy ${cls || ""}" data-copy="${esc(addr(e))}" data-k="${cls || "copy"}-${esc(e.id)}" aria-label="Copy ${esc(addr(e))}" title="Copy ${esc(addr(e))}"><svg aria-hidden="true"><use href="#i-copy"/></svg></button>`;

  function renderNames() {
    const s = S.status, by = (k) => s.endpoints.filter((e) => e.kind === k);
    const g = by("global")[0], gOK = g && g.status !== "down";
    const best = gOK ? g : s.endpoints.find((e) => e.status === "operational") || g;
    $("primary").innerHTML = best ? `<code>${esc(addr(best))}</code>${copyBtn(best, "big")}${gOK ? "" : `<small>The global name does not answer at this time. ${esc(best.label)} is operational.</small>`}` : "";

    const row = (e) => {
      const lag = e.behind_network == null ? e.behind_best : e.behind_network;
      return `<tr id="r-${esc(e.id)}">
        <td class="name"><b>${esc(e.label)}</b><code>${esc(addr(e))}</code></td>
        <td class="status">${st(e.status)}${e.status === "operational" ? "" : `<small>${esc(e.reason)}</small>`}</td>
        <td class="n r" data-l="Block">${num(e.height)}${lag ? ` <small>${num(lag)} behind</small>` : ""}</td>
        <td class="n r" data-l="Probe">${e.latency_ms == null ? "—" : `${num(e.latency_ms)} ms`}</td>
        <td class="r act">${copyBtn(e)}</td></tr>`;
    };
    $("names").innerHTML = `<table><thead><tr><th scope="col">Name</th><th scope="col">Status</th><th scope="col" class="r">Latest block</th>
      <th scope="col" class="r">Latency, probe</th><th scope="col" class="r"><span class="sr">Copy</span></th></tr></thead>
      <tbody>${[...by("global"), ...by("area")].map(row).join("")}</tbody><tbody class="gap">${by("region").map(row).join("")}</tbody></table>`;
  }

  // ---- Private queries ----
  function renderPIR() {
    const p = S.status.pir, bad = p.products.filter((x) => x.status !== "operational");
    $("pir-sum").innerHTML = `${icon(p.status === "operational" ? "operational" : p.status)}<span>Private queries (PIR) <small>${bad.length ? `${bad.map((x) => esc(x.label)).join(", ")}: ${bad.length === 1 ? esc(bad[0].reason.toLowerCase()) : "not normal"}` : `all ${p.products.length} products ready`}</small></span>`;
    $("pir").innerHTML = `<table><thead><tr><th scope="col">Product</th><th scope="col">Status</th><th scope="col" class="r">Data up to block</th><th scope="col" class="r">Latency, probe</th></tr></thead><tbody>${p.products.map((x) => `<tr>
        <td class="name wide"><b>${esc(x.label)}</b><small>${esc(x.description)}</small></td>
        <td class="status">${st(x.status)}${x.status === "operational" ? "" : `<small>${esc(x.reason)}</small>`}</td>
        <td class="n r" data-l="Block">${num(x.height)}${x.behind_network ? ` <small>${num(x.behind_network)} behind</small>` : ""}</td>
        <td class="n r" data-l="Probe">${x.latency_ms == null ? "—" : `${num(x.latency_ms)} ms`}</td></tr>`).join("")}</tbody></table>`;
  }

  // ---- Uptime ----
  function pct(days) {
    let n = 0, up = 0;
    for (const d of days || []) { n += d.checks; up += d.up; }
    if (!n) return null;
    const p = (100 * up) / n;
    return p < 100 && p > 99.99 ? "99.99" : p.toFixed(2); // never round downtime up to 100
  }
  const daysWith = (days) => (days || []).filter((d) => d.checks).length;

  function dayInfo(d, interval) {
    if (!d || !d.checks) return { cls: "b-none", text: "No data" };
    const down = d.checks - d.up, f = down / d.checks, deg = d.degraded / d.checks;
    const cls = f >= 0.05 ? "b-down" : f > 0.001 ? "b-degraded" : deg >= 0.01 ? "b-failover" : "b-ok";
    const parts = [`${((100 * d.up) / d.checks).toFixed(2)}% up`];
    if (down) parts.push(`${span(down * interval)} down`);
    if (d.degraded) parts.push(`${span(d.degraded * interval)} failover or lag`);
    return { cls, text: parts.join("\n") };
  }

  function renderUptime() {
    const H = S.history, s = S.status, box = $("uptime"), sum = $("up-sum");
    if (!H) { sum.innerHTML = "<span>Uptime <small>no history data</small></span>"; box.innerHTML = ""; return; }
    const g = s.endpoints.find((e) => e.kind === "global"), gp = g ? pct(H.uptime[g.id]) : null, gd = g ? daysWith(H.uptime[g.id]) : 0;
    sum.innerHTML = `<span>Uptime <small>${gp == null ? "no checks yet" : `${gp}% for ${esc(g.host)} over ${gd} ${gd === 1 ? "day" : "days"} with checks`}</small></span>`;
    const end = Date.parse(H.generated_at.slice(0, 10) + "T00:00:00Z");
    const dates = Array.from({ length: H.days }, (_, i) => new Date(end - (H.days - 1 - i) * 864e5).toISOString().slice(0, 10));
    const row = (key, label, host) => {
      const byDate = Object.fromEntries((H.uptime[key] || []).map((d) => [d.date, d]));
      const p = pct(H.uptime[key]), nd = daysWith(H.uptime[key]);
      const bars = dates.map((d) => `<i class="${dayInfo(byDate[d], s.interval_seconds).cls}"></i>`).join("");
      return `<div class="up"><span class="who">${esc(label)}${host ? `<code>${esc(host)}</code>` : ""}</span>
        <div class="bars" tabindex="0" role="slider" aria-orientation="horizontal" aria-label="${esc(label)}: day" aria-valuemin="1" aria-valuemax="${dates.length}"
          aria-valuenow="${dates.length}" aria-valuetext="${p == null ? "No data" : `${p}% uptime over ${nd} ${nd === 1 ? "day" : "days"} with checks`}" data-key="${esc(key)}" data-k="up-${esc(key)}">${bars}</div>
        <span class="pct" title="${nd} ${nd === 1 ? "day" : "days"} with checks">${p == null ? "—" : p + "%"}</span></div>`;
    };
    const eps = (f) => s.endpoints.filter(f).map((e) => row(e.id, e.label, e.host)).join("");
    box.innerHTML = `<div class="up-group">${eps((e) => e.kind !== "region")}</div><div class="up-group">${eps((e) => e.kind === "region")}</div>
      <div class="up-group">${s.pir.products.map((p) => row("pir." + p.id, `PIR: ${p.label}`)).join("")}</div>`;
    box._dates = dates;
  }

  function showDay(bars, i) {
    const H = S.history, dates = $("uptime")._dates;
    if (!H || !dates) return;
    i = Math.max(0, Math.min(dates.length - 1, i));
    const d = (H.uptime[bars.dataset.key] || []).find((x) => x.date === dates[i]);
    const info = dayInfo(d, S.status.interval_seconds);
    bars.querySelectorAll("i.on").forEach((b) => b.classList.remove("on"));
    const bar = bars.children[i];
    bar.classList.add("on");
    bars.dataset.i = i;
    bars.setAttribute("aria-valuenow", i + 1);
    bars.setAttribute("aria-valuetext", `${day(dates[i])}: ${info.text.replace(/\n/g, ", ")}`);
    showTip(bar, `${day(dates[i])}\n${info.text}`);
  }

  function hideDay(bars) {
    bars.querySelectorAll("i.on").forEach((b) => b.classList.remove("on"));
    hideTip();
  }

  // ---- Incidents ----
  function renderIncidents() {
    const H = S.history, s = S.status, box = $("incidents");
    if (!H) { box.innerHTML = '<p class="empty">No history data.</p>'; return; }
    if (!H.incidents.length) {
      const first = Object.values(H.uptime).flat().filter((d) => d.checks).map((d) => d.date).sort()[0];
      box.innerHTML = `<p class="empty">${first ? `No incidents since checks began on ${day(first)}.` : "No checks yet."}</p>`;
      return;
    }
    const names = Object.fromEntries([...s.endpoints.map((e) => [e.id, e.host]), ...s.pir.products.map((p) => ["pir." + p.id, `PIR ${p.label}`])]);
    const sev = { major: "c-down", minor: "c-degraded", maintenance: "c-failover" };
    const one = (x) => {
      const open = !x.resolved_at;
      const length = open ? `ongoing for ${ago(secs(x.started_at))}` : span((Date.parse(x.resolved_at) - Date.parse(x.started_at)) / 1000);
      const ups = (x.updates || []).map((u) => `<li><time datetime="${esc(u.at)}">${esc(utc(u.at).slice(-9, -4))}</time>${esc(u.text)}</li>`).join("");
      return `<article class="inc"><h3>${esc(x.title)}<span class="tag ${sev[x.severity] || ""}">${open ? "Ongoing" : esc(x.severity)}</span></h3>
        <p><time datetime="${esc(x.started_at)}">${esc(utc(x.started_at))}</time> · ${esc(length)}${x.affected && x.affected.length ? ` · ${x.affected.map((a) => esc(names[a] || a)).join(", ")}` : ""}</p>
        ${ups ? `<ul>${ups}</ul>` : ""}</article>`;
    };
    const sorted = [...H.incidents].sort((a, b) => !!a.resolved_at - !!b.resolved_at || b.started_at.localeCompare(a.started_at)); // ongoing first, then newest
    const first = sorted.slice(0, 5), more = sorted.slice(5);
    box.innerHTML = first.map(one).join("") + (more.length ? `<details class="more"><summary data-k="more">${plural(more.length, "older incident")}</summary>${more.map(one).join("")}</details>` : "");
  }

  // ---- Page furniture ----
  function renderNotices() {
    const s = S.status, out = [];
    if (S.error) out.push(`<p class="notice">${esc(S.error)}</p>`);
    if (s && s.mock) out.push('<p class="notice info"><strong>Sample data.</strong> This page shows test data, not the live servers.</p>');
    $("notices").innerHTML = out.join("");
  }

  function renderHow() {
    $("link-status").href = `${dir}/status.json`;
    $("link-history").href = `${dir}/history.json`;
  }

  function render() {
    const s = S.status;
    renderNotices();
    if (!s) return;
    const a = document.activeElement, key = a && a.dataset ? a.dataset.k : "";
    const openMore = !!document.querySelector("details.more[open]");
    S.stale = !s.mock && secs(s.generated_at) > 3 * s.interval_seconds + 60;
    const cardKey = cardFor ? cardFor.dataset.k : "";
    hideTip();
    renderTop(); renderNames(); renderPIR(); renderUptime(); renderIncidents(); renderHow();
    if (openMore) { const d = document.querySelector("details.more"); if (d) d.open = true; }
    if (key) { const again = document.querySelector(`[data-k="${CSS.escape(key)}"]`); if (again) again.focus({ preventScroll: true }); }
    if (cardKey && !key) { const m = document.querySelector(`[data-k="${CSS.escape(cardKey)}"]`); if (m && m.matches(":hover")) showCard(m); }
    tick();
  }

  function tick() {
    const s = S.status;
    if (!s) return;
    const age = secs(s.generated_at), el = $("updated");
    const stale = !s.mock && age > 3 * s.interval_seconds + 60;
    el.className = `updated${stale ? " late" : ""}`;
    el.textContent = `Updated ${ago(age)} ago`;
    el.title = utc(s.generated_at);
    if (stale !== S.stale) render();
  }

  // ---- Data ----
  async function getJSON(name) {
    const r = await fetch(`${dir}/${name}?t=${Math.floor(Date.now() / 1000)}`, { cache: "no-store" });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  }

  let timer = 0;
  async function load() {
    clearTimeout(timer);
    let changed = false;
    try {
      const s = await getJSON("status.json");
      if (!/^fastz-status\/1$/.test(s.schema)) throw new Error(`unknown schema ${s.schema}`);
      const fresh = !S.status || S.status.generated_at !== s.generated_at;
      if (fresh || S.loads % 10 === 0 || !S.history) {
        try { S.history = await getJSON("history.json"); } catch (e) { /* the page works without history */ }
      }
      changed = fresh || !!S.error;
      S.status = s; S.error = "";
    } catch (e) {
      changed = !S.error;
      S.error = S.status ? "Cannot get new status data. This page shows the last data that it got." : "Cannot load the status data. Try again in a minute.";
      if (!S.status) { $("verdict").textContent = "Status not available"; $("verdict-detail").textContent = "The status data did not load. The servers can be fine."; $("updated").textContent = "No data"; }
    }
    S.loads++;
    if (changed) render();
    // Next load: soon after the next check is due. Sample data does not change.
    let wait = 30;
    if (S.status && !S.error) {
      const due = S.status.interval_seconds + 8 - secs(S.status.generated_at);
      wait = S.status.mock ? 300 : due > 5 ? Math.min(due, 300) : 20;
    }
    timer = setTimeout(load, wait * 1000);
  }

  // ---- Check from my connection ----
  // Other operators, for comparison only. The CSP in index.html allows exactly these origins.
  const OTHERS = [
    { id: "x-zecrocks", host: "zec.rocks", label: "zec.rocks", path: "/", other: true },
    { id: "x-zecglobal", host: "status.zec.global", label: "status.zec.global", path: "/", other: true },
  ];

  // The same measurement for each target: one request opens the connection, then the
  // median of three. No target sends CORS headers, so the answer is opaque: a resolved
  // fetch proves DNS, TCP, TLS and an HTTP answer, and gives the time to that answer.
  async function reach(t) {
    const get = () => fetch(`https://${t.host}${t.path}?t=${Date.now()}`, { mode: "no-cors", cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer", signal: AbortSignal.timeout(8000) });
    try {
      await get();
      const times = [];
      for (let i = 0; i < 3; i++) { const t0 = performance.now(); await get(); times.push(performance.now() - t0); }
      return { ok: true, ms: Math.max(1, Math.round(times.sort((x, y) => x - y)[1])) };
    } catch (e) {
      return { ok: false };
    }
  }

  function mineVerdict(rows) {
    const ours = rows.filter((r) => !r.other), others = rows.filter((r) => r.other);
    const ok = ours.filter((r) => r.ok), bad = ours.filter((r) => !r.ok), otherOK = others.filter((r) => r.ok);
    const probeFine = !S.stale && bad.some((r) => r.status !== "down");
    const near = ok.filter((r) => r.kind === "region")[0];
    const closest = near ? `Closest region: ${near.label}, ${near.ms} ms.` : "";
    if (ok.length === ours.length) return ["operational", closest];
    if (ok.length) {
      return ["degraded", `${closest} No answer from ${bad.map((r) => r.host).join(", ")}: ${probeFine ? "our probe reaches them, so look at your network." : "our probe has the same problem."}`];
    }
    if (otherOK.length) {
      return ["down", `No fastz name answers, but ${otherOK.map((r) => r.label).join(" and ")} ${otherOK.length === 1 ? "does" : "do"}. ${probeFine ? "Our probe reaches fastz: look at your VPN, firewall or DNS filter." : "Our probe has the same problem: it is probably on our side."}`];
    }
    return ["down", "Nothing answers, also not the other operators: the problem is probably your connection."];
  }

  function renderMine() {
    const rows = S.mineRows;
    if (!rows) return;
    const [cls, text] = mineVerdict(rows);
    $("mine-verdict").innerHTML = `${icon(cls)}<span>${esc(text)}</span>`;
    const max = Math.max(1, ...rows.filter((r) => r.ok).map((r) => r.ms));
    $("mine-rank").innerHTML = rows.map((r) => `<li class="${r.other ? "other" : ""}${r.ok ? "" : " fail"}">
      <span class="who"><code>${esc(r.host)}</code> <small>${r.other ? "other operator" : esc(r.label)}</small></span>
      <svg class="bar" viewBox="0 0 100 4" preserveAspectRatio="none" aria-hidden="true"><rect width="${r.ok ? Math.max(1, (100 * r.ms) / max).toFixed(1) : 0}" height="4"/></svg>
      <span class="ms">${r.ok ? `${num(r.ms)} ms` : "no answer"}</span></li>`).join("");
  }

  async function runMine() {
    const s = S.status, btn = $("mine-run");
    if (S.mineBusy) return;
    S.mineBusy = true; btn.disabled = true; btn.textContent = "Checking…";
    // The global name and each region. The continent names go to the same servers.
    const ours = (s ? s.endpoints : []).filter((e) => e.kind !== "area" && /^[a-z0-9.-]+$/i.test(e.host)).map((e) => ({ id: e.id, host: e.host, port: e.port || 443, label: e.label, kind: e.kind, status: e.status, path: "/health" }));
    const targets = [...ours, ...OTHERS];
    const res = await Promise.all(targets.map(reach));
    // Fastest first; no answer last.
    S.mineRows = targets.map((t, i) => ({ ...t, ...res[i] })).sort((x, y) => (y.ok - x.ok) || (x.ms - y.ms));
    S.mine = Object.fromEntries(S.mineRows.map((r) => [r.id, r]));
    S.mineBusy = false; btn.disabled = false; btn.textContent = "Check again";
    renderMine();
  }

  // ---- Events ----
  async function copy(btn) {
    const text = btn.dataset.copy;
    try {
      await navigator.clipboard.writeText(text);
    } catch (e) { // http pages and old browsers
      const ta = Object.assign(document.createElement("textarea"), { value: text });
      document.body.append(ta); ta.select();
      try { document.execCommand("copy"); } finally { ta.remove(); btn.focus(); }
    }
    const use = btn.querySelector("use");
    btn.classList.add("done");
    use.setAttribute("href", "#i-check");
    $("live").textContent = `Copied ${text}`;
    setTimeout(() => { btn.classList.remove("done"); use.setAttribute("href", "#i-copy"); }, 1600);
  }

  function themeLabel() {
    const t = document.documentElement.dataset.theme || "auto";
    $("theme").textContent = t[0].toUpperCase() + t.slice(1);
    $("theme").setAttribute("aria-label", `Colour theme: ${t}. Change`);
  }

  document.addEventListener("click", (ev) => {
    const c = ev.target.closest(".copy");
    if (c) copy(c);
  });
  $("mine-run").addEventListener("click", runMine);
  $("theme").addEventListener("click", () => {
    const root = document.documentElement, next = { "": "light", light: "dark", dark: "" }[root.dataset.theme || ""];
    if (next) root.dataset.theme = next; else delete root.dataset.theme;
    try { next ? localStorage.setItem("fastz-theme", next) : localStorage.removeItem("fastz-theme"); } catch (e) { /* not stored */ }
    themeLabel();
  });

  // Map markers: a card on hover, on keyboard focus and on tap. Escape or blur closes it.
  const map = $("map"), card = $("card");
  const markOf = (t) => (t && t.closest ? t.closest(".pin, .lwd") : null);
  let touch = false, wasOpen = false, passTab = false;
  map.addEventListener("pointerover", (ev) => { const m = markOf(ev.target); if (m && ev.pointerType !== "touch") showCard(m); });
  map.addEventListener("pointerout", (ev) => { const m = markOf(ev.target); if (m && !m.contains(ev.relatedTarget)) hideCardSoon(); });
  map.addEventListener("pointerdown", (ev) => { touch = ev.pointerType === "touch"; wasOpen = !!cardFor && cardFor === markOf(ev.target); });
  map.addEventListener("click", (ev) => {
    const m = markOf(ev.target);
    if (m && touch && !wasOpen) { ev.preventDefault(); showCard(m); } // first tap: card; second tap on a region: its table row
  });
  map.addEventListener("focusin", (ev) => { const m = markOf(ev.target); if (m) showCard(m); });
  map.addEventListener("focusout", () => { passTab = false; hideCardSoon(); });
  map.addEventListener("keydown", (ev) => {
    const btn = card.querySelector(".copy");
    if (ev.key === "Tab" && !ev.shiftKey && cardFor && btn && !passTab) { ev.preventDefault(); btn.focus(); } // Tab goes into the card
  });
  card.addEventListener("pointerleave", hideCardSoon);
  card.addEventListener("focusout", hideCardSoon);
  card.addEventListener("keydown", (ev) => {
    if (ev.key !== "Tab" || !cardFor) return;
    ev.preventDefault(); // back to the marker; the next Tab goes on from there
    const m = cardFor;
    passTab = !ev.shiftKey;
    m.focus();
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape" || !cardFor) return;
    const m = cardFor, inCard = card.contains(document.activeElement);
    hideCard();
    if (inCard) m.focus();
  });
  document.addEventListener("pointerdown", (ev) => { if (cardFor && !card.contains(ev.target) && !markOf(ev.target)) hideCard(); });
  document.addEventListener("visibilitychange", () => document.documentElement.classList.toggle("paused", document.hidden));
  small.addEventListener("change", renderMap);

  const up = $("uptime");
  const barsOf = (t) => (t.closest ? t.closest(".bars") : null);
  up.addEventListener("pointermove", (ev) => {
    const bars = barsOf(ev.target);
    if (!bars) return;
    const r = bars.getBoundingClientRect();
    showDay(bars, Math.floor(((ev.clientX - r.left) / r.width) * bars.children.length));
  });
  up.addEventListener("pointerout", (ev) => { const bars = barsOf(ev.target); if (bars && !bars.contains(ev.relatedTarget)) hideDay(bars); });
  up.addEventListener("focusin", (ev) => { const bars = barsOf(ev.target); if (bars && bars.matches(":focus-visible")) showDay(bars, +(bars.dataset.i ?? bars.children.length - 1)); });
  up.addEventListener("focusout", (ev) => { const bars = barsOf(ev.target); if (bars) hideDay(bars); });
  up.addEventListener("keydown", (ev) => {
    const bars = barsOf(ev.target);
    if (!bars) return;
    const n = bars.children.length, i = +(bars.dataset.i ?? n - 1);
    const to = { ArrowLeft: i - 1, ArrowDown: i - 1, ArrowRight: i + 1, ArrowUp: i + 1, Home: 0, End: n - 1, PageDown: i - 7, PageUp: i + 7 }[ev.key];
    if (to === undefined) return;
    ev.preventDefault();
    showDay(bars, to);
  });

  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
  themeLabel();
  fetch("config.json").then((r) => (r.ok ? r.json() : {})).then((c) => { S.lwd = Array.isArray(c.lwd_nodes) ? c.lwd_nodes : []; renderMap(); }).catch(() => {});
  setInterval(tick, 1000);
  load();
})();
