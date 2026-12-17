// Serves the page (static files) and the two data files of the collector.
// GET /data/status.json and /data/history.json come from D1 with edge + isolate caching.
// The collector writes them with PUT and the token in the secret PUSH_TOKEN.
const UPSERT =
  "INSERT INTO files (name, body, updated_at) VALUES (?1, ?2, ?3) " +
  "ON CONFLICT(name) DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at";
const SELECT_BODY = "SELECT body, updated_at FROM files WHERE name = ?1";
const SELECT_META = "SELECT updated_at, length(CAST(body AS BLOB)) AS byte_len FROM files WHERE name = ?1";
const MAX_BYTES = 1_500_000; // one value in the database must stay below 2 MB
const CACHE_TTL_SEC = 15;
const MISS_TTL_SEC = 5;

const enc = new TextEncoder();
const memCache = new Map();
const inflight = new Map();

export function _resetCacheForTests() {
  memCache.clear();
  inflight.clear();
}

async function sameToken(given, want) {
  const [a, b] = await Promise.all([given, want].map((v) => crypto.subtle.digest("SHA-256", enc.encode(v))));
  return crypto.subtle.timingSafeEqual(a, b);
}

function waitUntil(ctx, promise) {
  if (!promise) return;
  if (ctx && typeof ctx.waitUntil === "function") {
    ctx.waitUntil(promise);
  }
}

function etagFor(updatedAt) {
  return `"${updatedAt}"`;
}

function matchesIfNoneMatch(request, etag) {
  if (!etag) return false;
  const header = request.headers.get("if-none-match");
  if (!header) return false;
  const target = etag.replace(/^W\//, "");
  return header
    .split(",")
    .map((part) => part.trim())
    .some((tag) => tag === "*" || tag.replace(/^W\//, "") === target);
}

function dataHeaders(entry) {
  const headers = new Headers({
    "access-control-allow-origin": "*",
    "x-content-type-options": "nosniff",
  });
  if (entry.status === 200) {
    headers.set("content-type", "application/json; charset=utf-8");
    headers.set("cache-control", `public, max-age=${CACHE_TTL_SEC}, s-maxage=${CACHE_TTL_SEC}`);
    if (entry.updatedAt) headers.set("etag", etagFor(entry.updatedAt));
    if (entry.byteLen != null) headers.set("content-length", String(entry.byteLen));
  } else {
    headers.set("content-type", "text/plain; charset=utf-8");
    headers.set("cache-control", `public, max-age=${MISS_TTL_SEC}, s-maxage=${MISS_TTL_SEC}`);
  }
  return headers;
}

function responseFromEntry(request, entry) {
  const headers = dataHeaders(entry);
  if (entry.status === 200 && matchesIfNoneMatch(request, headers.get("etag"))) {
    headers.delete("content-type");
    headers.delete("content-length");
    return new Response(null, { status: 304, headers });
  }
  if (request.method === "HEAD") {
    return new Response(null, { status: entry.status, headers });
  }
  return new Response(entry.status === 200 ? entry.body : "No data yet\n", {
    status: entry.status,
    headers,
  });
}

function getMem(key) {
  const hit = memCache.get(key);
  if (!hit) return null;
  if (hit.expiresAt <= Date.now()) {
    memCache.delete(key);
    return null;
  }
  return hit;
}

function setMem(key, entry) {
  const ttlMs = (entry.status === 200 ? CACHE_TTL_SEC : MISS_TTL_SEC) * 1000;
  memCache.set(key, { ...entry, expiresAt: Date.now() + ttlMs });
}

function singleflight(key, fn) {
  const existing = inflight.get(key);
  if (existing) return existing;
  const p = Promise.resolve()
    .then(fn)
    .finally(() => inflight.delete(key));
  inflight.set(key, p);
  return p;
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const m = url.pathname.match(/^\/data\/(status|history)\.json$/);
    if (!m) return env.ASSETS.fetch(request);
    const name = `${m[1]}.json`;
    // Canonical cache keys ignore query parameters and client headers so callers cannot bypass cache.
    const cacheKey = new Request(new URL(`/data/${name}`, url.origin).toString(), { method: "GET" });
    const headCacheKey = new Request(new URL(`/__head/data/${name}`, url.origin).toString(), { method: "GET" });
    const edgeCache = globalThis.caches?.default;

    if (request.method === "PUT") {
      const given = (request.headers.get("authorization") || "").replace(/^Bearer /, "");
      if (!env.PUSH_TOKEN || !(await sameToken(given, env.PUSH_TOKEN))) return new Response("Not allowed\n", { status: 401 });
      const body = await request.text();
      if (enc.encode(body).byteLength > MAX_BYTES) return new Response("Too large\n", { status: 413 });
      try {
        JSON.parse(body);
      } catch {
        return new Response("Not JSON\n", { status: 400 });
      }
      await env.DB.prepare(UPSERT).bind(name, body, new Date().toISOString()).run();
      memCache.delete(`get:${name}`);
      memCache.delete(`head:${name}`);
      if (edgeCache) waitUntil(ctx, Promise.all([edgeCache.delete(cacheKey), edgeCache.delete(headCacheKey)]));
      return new Response(null, { status: 204 });
    }

    if (request.method !== "GET" && request.method !== "HEAD") {
      return new Response("Method not allowed\n", { status: 405, headers: { allow: "GET, HEAD, PUT" } });
    }

    // 1. Cloudflare edge cache (shared across isolates in the PoP, serves both GET and HEAD).
    if (edgeCache) {
      const cached =
        (await edgeCache.match(cacheKey)) || (request.method === "HEAD" ? await edgeCache.match(headCacheKey) : undefined);
      if (cached) {
        if (cached.status === 200 && matchesIfNoneMatch(request, cached.headers.get("etag"))) {
          cached.body?.cancel?.();
          const headers = new Headers(cached.headers);
          headers.delete("content-type");
          headers.delete("content-length");
          return new Response(null, { status: 304, headers });
        }
        if (request.method === "HEAD") {
          cached.body?.cancel?.();
          return new Response(null, { status: cached.status, headers: cached.headers });
        }
        return cached;
      }
    }

    // 2. Isolate-local cache + coalesced D1 reads.
    if (request.method === "HEAD") {
      const hit = getMem(`get:${name}`) || getMem(`head:${name}`);
      if (hit) return responseFromEntry(request, hit);

      const entry = await singleflight(`head:${name}`, async () => {
        const row = await env.DB.prepare(SELECT_META).bind(name).first();
        const resEntry = row
          ? { status: 200, body: null, updatedAt: row.updated_at, byteLen: Number(row.byte_len) }
          : { status: 404, body: null, updatedAt: null, byteLen: null };
        setMem(`head:${name}`, resEntry);
        if (edgeCache) {
          const cacheResp = new Response(null, {
            status: resEntry.status,
            headers: dataHeaders(resEntry),
          });
          waitUntil(ctx, edgeCache.put(headCacheKey, cacheResp));
        }
        return resEntry;
      });
      return responseFromEntry(request, entry);
    }

    const hit = getMem(`get:${name}`);
    if (hit) return responseFromEntry(request, hit);

    const entry = await singleflight(`get:${name}`, async () => {
      const row = await env.DB.prepare(SELECT_BODY).bind(name).first();
      const resEntry = row
        ? { status: 200, body: row.body, updatedAt: row.updated_at, byteLen: enc.encode(row.body).byteLength }
        : { status: 404, body: null, updatedAt: null, byteLen: null };
      setMem(`get:${name}`, resEntry);
      if (edgeCache) {
        const cacheResp = new Response(resEntry.status === 200 ? resEntry.body : "No data yet\n", {
          status: resEntry.status,
          headers: dataHeaders(resEntry),
        });
        waitUntil(ctx, edgeCache.put(cacheKey, cacheResp));
      }
      return resEntry;
    });
    return responseFromEntry(request, entry);
  },
};
