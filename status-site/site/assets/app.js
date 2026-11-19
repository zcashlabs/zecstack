// fastz.cash status page. Reads data/status.json and data/history.json; no framework.
// Schema: ../schema/status.schema.json and ../schema/history.schema.json.
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (n) => (n == null ? "—" : Number(n).toLocaleString("en-US"));
  const plural = (n, w) => `${num(n)} ${w}${n === 1 ? "" : "s"}`;

  // ?data=data/mock-incident shows a different data directory of this site.
  const dir = (() => {
    const d = new URLSearchParams(location.search).get("data");
    return d && /^[a-z0-9][a-z0-9_\-/]*$/i.test(d) ? d.replace(/\/+$/, "") : "data";
  })();

  const S = { status: null, history: null, error: "", loads: 0, mine: {}, mineBusy: false, stale: false };

  const WORD = { operational: "Operational", failover: "Failover", degraded: "Degraded", down: "Down", unknown: "Unknown" };
  const icon = (s) => `<svg class="c-${esc(s)}" aria-hidden="true"><use href="#i-${WORD[s] ? s : "unknown"}"/></svg>`;
  const st = (s) => `<span class="st">${icon(s)}<span>${WORD[s] || WORD.unknown}</span></span>`;

  // ---- Time ----
  const secs = (iso) => Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
  const ago = (s) => (s < 90 ? `${s} s` : s < 5400 ? `${Math.round(s / 60)} min` : s < 172800 ? `${Math.round(s / 3600)} h` : `${Math.round(s / 86400)} d`);
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const day = (d) => `${MONTHS[+d.slice(5, 7) - 1]} ${+d.slice(8, 10)}`;
  const utc = (iso) => `${day(iso)}, ${new Date(iso).toISOString().slice(11, 16)} UTC`;
  const span = (s) => (s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`);
  const rel = (iso) => `<time datetime="${esc(iso)}" data-ts="${esc(iso)}" title="${esc(utc(iso))}">${ago(secs(iso))} ago</time>`;

  // ---- Verdict ----
  function issues(s) {
    const regions = s.endpoints.filter((e) => e.kind === "region" && e.status !== "operational");
    const shared = s.endpoints.filter((e) => e.kind !== "region" && e.status !== "operational");
    const pir = s.pir.products.filter((p) => p.status !== "operational").map((p) => ({ label: `Private queries, ${p.label}`, reason: p.reason, status: p.status }));
    return { regions, shared, pir, all: [...shared.filter((e) => e.status === "down"), ...regions, ...shared.filter((e) => e.status !== "down"), ...pir] };
  }

  function verdict(s) {
    const o = s.overall, is = issues(s);
    const global = s.endpoints.find((e) => e.kind === "global");
    if (S.stale) {
      return ["stale", "Status data is old", `The last check was ${ago(secs(s.generated_at))} ago. The data on this page can be wrong. Use “Check from my connection” for a live test.`, []];
    }
    if (o.status === "operational") {
      return ["operational", "All systems operational", `All ${o.regions_total} regions answer wallet requests from their own servers. Private queries are ready.`, []];
    }
    if (o.status === "degraded") {
      const onlyFailover = is.all.length && is.all.every((e) => e.status === "failover");
      const n = is.regions.length;
      const title = onlyFailover && n ? `Wallets work. ${n === 1 ? `${is.regions[0].label} is` : `${n} regions are`} on failover.` : "Wallets work, with some problems.";
      const lead = onlyFailover ? "A different region answers for it. You do not have to change your wallet settings." : "The servers answer wallet requests, but not all is normal.";
      return ["degraded", title, lead, is.all];
    }
    const hint = global && global.status !== "down" ? ` The global name ${global.host} still answers.` : " Use a region name that is serving.";
    const dead = o.regions_total - o.regions_serving;
    const lead = dead ? `${dead} of ${plural(o.regions_total, "region")} ${dead === 1 ? "does" : "do"} not answer.` : "Some services do not answer.";
    return [o.status, o.status === "major_outage" ? "Major outage" : "Partial outage", lead + hint, is.all];
  }

  function pct(days) {
    let n = 0, up = 0;
    for (const d of days || []) { n += d.checks; up += d.up; }
    if (!n) return null;
    const p = (100 * up) / n;
    return p < 100 && p > 99.99 ? "99.99" : p.toFixed(2); // never round downtime up to 100
  }

  function renderHero() {
    const s = S.status, [cls, title, detail, items] = verdict(s);
    const h = $("verdict");
    h.className = `s-${cls}`;
    h.textContent = title;
    $("verdict-detail").textContent = detail;
    $("verdict-list").innerHTML = items.slice(0, 6).map((e) => `<li>${icon(e.status)}<span><b>${esc(e.label)}</b><span class="sr">, ${WORD[e.status] || WORD.unknown}</span> ${esc(e.reason.replace(/\.$/, ""))}</span></li>`).join("") +
      (items.length > 6 ? `<li><span>And ${items.length - 6} more: see the tables.</span></li>` : "");
    const net = s.network, o = s.overall;
    const lag = net.reference_height == null || net.best_height == null ? null : Math.max(0, net.reference_height - net.best_height);
    const g = s.endpoints.find((e) => e.kind === "global");
    const series = S.history && g ? S.history.uptime[g.id] : null;
    const p = pct(series);
    $("stats").innerHTML = [
      ["Regions serving", `${o.regions_serving}<small>of ${o.regions_total}</small>`],
      [`Latest block${net.chain ? `, ${esc(net.chain)}net` : ""}`, num(net.best_height)],
      ["Behind the network", lag == null ? "—<small>no reference</small>" : `${num(lag)}<small>block${lag === 1 ? "" : "s"}</small>`],
      [`Global uptime, ${series ? series.filter((d) => d.checks).length : 0} d`, p == null ? "—" : `${p}<small>%</small>`],
    ].map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  }

  // ---- Endpoint picker ----
  const addr = (e) => `${e.host}:${e.port || 443}`;

  function epRow(e) {
    const m = S.mine[e.id];
    const mine = !m ? "" : m.ok ? ` · <b>${num(m.ms)} ms from you</b>` : ` · <b class="c-down">no answer from you</b>`;
    const note = e.status === "operational" ? "" : ` · ${WORD[e.status] || WORD.unknown}`;
    return `<div class="ep">${icon(e.status)}<code>${esc(addr(e))}</code>
      <button type="button" class="copy" data-copy="${esc(addr(e))}" data-k="copy-${esc(e.id)}" aria-label="Copy ${esc(addr(e))}"><svg aria-hidden="true"><use href="#i-copy"/></svg><span>Copy</span></button>
      <small>${esc(e.label)}<span class="sr">, ${WORD[e.status] || WORD.unknown}</span>${note}${mine}</small></div>`;
  }

  function renderPicker() {
    const s = S.status, by = (k) => s.endpoints.filter((e) => e.kind === k);
    const g = by("global")[0];
    $("use-lede").textContent = !g || g.status !== "down"
      ? "Use the global name. It sends your wallet to the nearest region that is ready, and moves you when a region fails."
      : "The global name does not answer at this time. Use a continent or region name that is serving.";
    $("picker").innerHTML = `
      <div class="group best"><h3>Global ${g && g.status !== "down" ? '<span class="badge">Recommended</span>' : ""}</h3>
        <p>Best for most wallets, in all parts of the world. Enter it as the custom server in your wallet.</p>${by("global").map(epRow).join("")}</div>
      <div class="group"><h3>One continent</h3>
        <p>Keeps your wallet on servers in one continent. In South America, use the global name or the region name.</p>${by("area").map(epRow).join("")}</div>
      <div class="group"><h3>One region</h3>
        <p>Always the same location. If that server is not ready, a different region answers for it.</p>${by("region").map(epRow).join("")}</div>`;
  }

  // ---- Regions: map and tables ----
  function renderMap() {
    const M = window.FASTZ_MAP, s = S.status;
    if (!M) return;
    const pins = s.endpoints.filter((e) => e.kind === "region" && e.lat != null && e.lon != null)
      .map((e) => ({ e, x: (e.lon - M.lon0) * M.scale, y: (M.lat1 - e.lat) * M.scale }));
    const g = pins.map((p) => {
      // The label goes below the pin; above when a second pin is near on the right.
      const near = pins.some((q) => q !== p && q.x > p.x && q.x - p.x < 70 && Math.abs(q.y - p.y) < 40);
      const lag = p.e.behind_network ? `, ${plural(p.e.behind_network, "block")} behind` : "";
      return `<a class="pin c-${esc(p.e.status)}" href="#r-${esc(p.e.id)}" transform="translate(${p.x.toFixed(1)} ${p.y.toFixed(1)})">
        <title>${esc(p.e.label)}: ${WORD[p.e.status] || WORD.unknown}${lag}</title>
        <circle class="halo" r="15"/>${p.e.status === "operational" ? "" : '<circle class="ring" r="12"/>'}<circle class="dot" r="7.5"/>
        <text class="${near ? "above" : "below"}" y="${near ? -19 : 30}">${esc(p.e.id.toUpperCase())}</text></a>`;
    }).join("");
    $("map").innerHTML = `<svg viewBox="-14 -6 ${M.width + 28} ${M.height + 18}" role="group" aria-label="Map of the regions. Each pin links to its row in the table.">
      <path class="land" d="${M.d}" stroke-dasharray="0 ${M.pitch}"/>${g}</svg>`;
  }

  function serverCell(e) {
    if (!e.version) return '<span class="quiet">—</span>';
    const node = (e.node || "").replace(/^\/|\/$/g, "").replace(":", " ");
    return `${esc((e.vendor || "").toLowerCase())} ${esc(e.version)}${node ? `<small>${esc(node)}</small>` : ""}`;
  }

  function epTable(caption, rows, labelOf) {
    const body = rows.map((e) => {
      let why = e.status === "operational" ? "" : e.reason;
      if (e.kind !== "region" && e.routed_to) why = `${why ? why + " " : ""}The probe got ${labelOf[e.routed_to] || e.routed_to}.`;
      if (e.inside && e.inside.serving_for && e.inside.serving_for.length) why += `${why ? " " : ""}Also answers for ${e.inside.serving_for.map((r) => labelOf[r] || r).join(", ")}.`;
      return `<tr id="r-${esc(e.id)}">
        <td class="name"><strong>${esc(e.label)}</strong><small class="mono">${esc(e.host)}</small></td>
        <td class="wide" data-l="Status">${st(e.status)}${why ? `<small>${esc(why)}</small>` : ""}</td>
        <td class="n r" data-l="Block height">${num(e.height)}</td>
        <td class="n r" data-l="Behind network">${e.behind_network == null ? (e.behind_best == null ? "—" : num(e.behind_best)) : num(e.behind_network)}</td>
        <td class="n r" data-l="Latency">${e.latency_ms == null ? "—" : `${num(e.latency_ms)} ms`}${e.connect_ms == null ? "" : `<small>connect ${num(e.connect_ms)} ms</small>`}</td>
        <td class="srv" data-l="Server">${serverCell(e)}</td>
        <td class="n r" data-l="Checked">${rel(e.checked_at)}</td></tr>`;
    }).join("");
    return `<table><caption>${caption}</caption><thead><tr><th scope="col">Name</th><th scope="col">Status</th><th scope="col" class="r">Block height</th>
      <th scope="col" class="r">Behind network</th><th scope="col" class="r">Latency</th><th scope="col" class="srv">Server</th><th scope="col" class="r">Checked</th></tr></thead><tbody>${body}</tbody></table>`;
  }

  function renderRegions() {
    const s = S.status, labelOf = Object.fromEntries(s.endpoints.map((e) => [e.id, e.label]));
    const regions = s.endpoints.filter((e) => e.kind === "region");
    const where = s.probe && s.probe.location ? ` Latency is from the probe in ${s.probe.location}.` : " Latency is from the probe.";
    $("regions-lede").textContent = `${plural(regions.length, "region")}, each with its own full node. When a region is not ready, a different region answers for it.${where}`;
    $("regions").innerHTML = epTable("Regions", regions, labelOf) + epTable("Shared names", s.endpoints.filter((e) => e.kind !== "region"), labelOf);
    renderMap();
  }

  function renderPIR() {
    const s = S.status, p = s.pir;
    const from = s.endpoints.find((e) => e.id === p.served_from);
    $("pir-lede").textContent = `Private information retrieval lets a wallet ask for data, and the server cannot see what the wallet asked for.${from ? ` Served from ${from.label}; you get access through all names.` : ""}`;
    $("pir").innerHTML = `<table><thead><tr><th scope="col">Product</th><th scope="col">Status</th><th scope="col" class="r">Data up to block</th>
      <th scope="col" class="r">Behind network</th><th scope="col" class="r">Latency</th><th scope="col" class="r">Checked</th></tr></thead><tbody>${p.products.map((x) => `<tr>
        <td class="name"><strong>${esc(x.label)}</strong><small>${esc(x.description)}</small></td>
        <td class="wide" data-l="Status">${st(x.status)}${x.status === "operational" ? "" : `<small>${esc(x.reason)}</small>`}</td>
        <td class="n r" data-l="Data up to block">${num(x.height)}</td>
        <td class="n r" data-l="Behind network">${num(x.behind_network)}</td>
        <td class="n r" data-l="Latency">${x.latency_ms == null ? "—" : `${num(x.latency_ms)} ms`}</td>
        <td class="n r" data-l="Checked">${rel(x.checked_at)}</td></tr>`).join("")}</tbody></table>`;
  }

  // ---- Uptime ----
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
    const H = S.history, s = S.status, box = $("uptime");
    if (!H) { box.innerHTML = '<p class="empty">No history data.</p>'; return; }
    const end = Date.parse(H.generated_at.slice(0, 10) + "T00:00:00Z");
    const dates = Array.from({ length: H.days }, (_, i) => new Date(end - (H.days - 1 - i) * 864e5).toISOString().slice(0, 10));
    const row = (key, label, host) => {
      const byDate = Object.fromEntries((H.uptime[key] || []).map((d) => [d.date, d]));
      const p = pct(H.uptime[key]);
      const nd = (H.uptime[key] || []).filter((d) => d.checks).length;
      const bars = dates.map((d) => `<i class="${dayInfo(byDate[d], s.interval_seconds).cls}"></i>`).join("");
      return `<div class="up"><span class="who">${esc(label)}${host ? `<code>${esc(host)}</code>` : ""}</span>
        <div class="bars" tabindex="0" role="slider" aria-orientation="horizontal" aria-label="${esc(label)}: day" aria-valuemin="1" aria-valuemax="${dates.length}"
          aria-valuenow="${dates.length}" aria-valuetext="${p == null ? "No data" : `${p}% uptime over ${nd} ${nd === 1 ? "day" : "days"} with checks`}" data-key="${esc(key)}" data-k="up-${esc(key)}">${bars}</div>
        <span class="pct" title="${nd} ${nd === 1 ? "day" : "days"} with checks">${p == null ? "—" : p + "%"}</span></div>`;
    };
    const eps = (f) => s.endpoints.filter(f).map((e) => row(e.id, e.label, e.host)).join("");
    const axis = `<div class="axis" aria-hidden="true"><div><span>${day(dates[0])}</span><span>Today</span></div></div>`;
    box.innerHTML = `
      <div class="up-group"><h3>Shared names</h3>${eps((e) => e.kind !== "region")}</div>
      <div class="up-group"><h3>Regions</h3>${eps((e) => e.kind === "region")}</div>
      <div class="up-group"><h3>Private queries</h3>${s.pir.products.map((p) => row("pir." + p.id, p.label)).join("")}${axis}</div>`;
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
    const tip = $("tip"), r = bar.getBoundingClientRect();
    tip.textContent = `${day(dates[i])}\n${info.text}`;
    tip.hidden = false;
    const w = tip.offsetWidth;
    tip.style.left = `${Math.max(8, Math.min(document.documentElement.clientWidth - w - 8, r.left + r.width / 2 - w / 2)) + scrollX}px`;
    tip.style.top = `${r.top + scrollY - tip.offsetHeight - 8}px`;
  }

  function hideDay(bars) {
    bars.querySelectorAll("i.on").forEach((b) => b.classList.remove("on"));
    $("tip").hidden = true;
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
    const one = (x) => {
      const open = !x.resolved_at;
      const length = open ? `${ago(secs(x.started_at))} until now` : span((Date.parse(x.resolved_at) - Date.parse(x.started_at)) / 1000);
      const ups = (x.updates || []).map((u) => `<li><time datetime="${esc(u.at)}">${esc(utc(u.at).slice(-9))}</time>${esc(u.text)}</li>`).join("");
      return `<article class="inc"><time datetime="${esc(x.started_at)}">${esc(utc(x.started_at))}</time>
        <div><h3>${esc(x.title)} ${open ? '<span class="sev open">Ongoing</span>' : ""}<span class="sev ${esc(x.severity)}">${esc(x.severity)}</span></h3>
        <p class="meta">${esc(length)}${x.affected && x.affected.length ? ` · ${x.affected.map((a) => esc(names[a] || a)).join(", ")}` : ""}${x.auto ? " · found by the probe" : ""}</p>
        ${ups ? `<ul>${ups}</ul>` : ""}</div></article>`;
    };
    const sorted = [...H.incidents].sort((a, b) => !!a.resolved_at - !!b.resolved_at || b.started_at.localeCompare(a.started_at)); // ongoing first, then newest
    const first = sorted.slice(0, 6), more = sorted.slice(6);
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
    const s = S.status;
    $("how-probe").innerHTML = `Every ${esc(span(s.interval_seconds))}, a probe outside our network${s.probe && s.probe.location ? ` (${esc(s.probe.location)})` : ""} connects to each public name as a wallet does. It asks for the server information and the latest block, and reads <code>/health</code>.`;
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
    renderHero(); renderPicker(); renderRegions(); renderPIR(); renderUptime(); renderIncidents(); renderHow();
    if (openMore) { const d = document.querySelector("details.more"); if (d) d.open = true; }
    if (key) { const again = document.querySelector(`[data-k="${CSS.escape(key)}"]`); if (again) again.focus({ preventScroll: true }); }
    tick();
  }

  function tick() {
    const s = S.status;
    if (!s) return;
    const age = secs(s.generated_at), el = $("updated");
    const stale = !s.mock && age > 3 * s.interval_seconds + 60;
    el.className = `updated${stale ? " late" : ""}`;
    el.innerHTML = `Updated <b>${ago(age)} ago</b><br>${esc(utc(s.generated_at))}`;
    document.querySelectorAll("time[data-ts]").forEach((t) => { t.textContent = `${ago(secs(t.dataset.ts))} ago`; });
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
      if (!S.status) { $("verdict").textContent = "Status not available"; $("verdict-detail").textContent = "The status data did not load. The servers can be fine: use “Check from my connection”."; $("updated").textContent = "No data"; }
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
  async function reach(host) {
    // No CORS on the servers: the answer is opaque, but a resolved fetch proves
    // DNS, TCP, TLS and an HTTP answer. The second request measures the open connection.
    const url = () => `https://${host}/health?t=${Date.now()}`;
    const opt = () => ({ mode: "no-cors", cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer", signal: AbortSignal.timeout(8000) });
    try {
      await fetch(url(), opt());
      const t0 = performance.now();
      await fetch(url(), opt());
      return { ok: true, ms: Math.max(1, Math.round(performance.now() - t0)) };
    } catch (e) {
      return { ok: false };
    }
  }

  async function runMine() {
    const s = S.status, btn = $("mine-run"), out = $("mine-out");
    if (!s || S.mineBusy) return;
    S.mineBusy = true; btn.disabled = true; btn.textContent = "Checking…";
    const eps = s.endpoints.filter((e) => /^[a-z0-9.-]+$/i.test(e.host));
    const res = await Promise.all(eps.map((e) => reach(e.host)));
    S.mine = Object.fromEntries(eps.map((e, i) => [e.id, res[i]]));
    const ok = eps.filter((e, i) => res[i].ok), bad = eps.filter((e, i) => !res[i].ok);
    let msg;
    if (!bad.length) {
      const best = ok.filter((e) => e.kind === "region").sort((a, b) => S.mine[a.id].ms - S.mine[b.id].ms)[0];
      msg = `<b>All ${ok.length} names answer from your connection.</b>${best ? ` Your fastest region is ${esc(best.label)} (${S.mine[best.id].ms} ms).` : ""} If your wallet cannot sync, the cause is probably the wallet or its settings, not these servers.`;
    } else {
      const probeSees = bad.filter((e) => e.status !== "down").length;
      msg = `<b>${ok.length ? `${ok.length} of ${eps.length} names answer` : "No name answers"} from your connection.</b> No answer from: ${bad.map((e) => esc(e.host)).join(", ")}. ` +
        (probeSees && !S.stale ? "Our probe gets answers from them, so the cause is probably your network, VPN or firewall." : "Our probe also has problems with them: the cause is probably on our side.") +
        (ok.length ? ` You can use ${esc(addr(ok[0]))}.` : "");
    }
    out.innerHTML = msg;
    S.mineBusy = false; btn.disabled = false; btn.textContent = "Check again";
    renderPicker();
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
    btn.classList.add("done");
    btn.querySelector("span").textContent = "Copied";
    $("live").textContent = `Copied ${text}`;
    setTimeout(() => { btn.classList.remove("done"); const sp = btn.querySelector("span"); if (sp) sp.textContent = "Copy"; }, 1600);
  }

  function themeLabel() {
    $("theme").textContent = `Theme: ${document.documentElement.dataset.theme || "auto"}`;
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

  const up = $("uptime");
  const barsOf = (t) => (t.closest ? t.closest(".bars") : null);
  up.addEventListener("pointermove", (ev) => {
    const bars = barsOf(ev.target);
    if (!bars) return;
    const r = bars.getBoundingClientRect();
    showDay(bars, Math.floor(((ev.clientX - r.left) / r.width) * bars.children.length));
  });
  up.addEventListener("pointerleave", () => { $("tip").hidden = true; up.querySelectorAll("i.on").forEach((b) => b.classList.remove("on")); });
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
  setInterval(tick, 1000);
  load();
})();
