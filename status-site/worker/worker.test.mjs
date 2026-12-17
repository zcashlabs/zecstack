import assert from "node:assert/strict";
import { timingSafeEqual } from "node:crypto";
import { beforeEach, describe, it } from "node:test";
import worker, { _resetCacheForTests } from "./worker.js";

// Cloudflare Workers exposes timingSafeEqual on crypto.subtle; polyfill for Node tests.
if (typeof crypto.subtle.timingSafeEqual !== "function") {
  crypto.subtle.timingSafeEqual = (a, b) => timingSafeEqual(new Uint8Array(a), new Uint8Array(b));
}

function makeFakeEdgeCache() {
  const store = new Map();
  return {
    store,
    async match(req) {
      const key = typeof req === "string" ? req : req.url;
      const hit = store.get(key);
      return hit ? hit.clone() : undefined;
    },
    async put(req, res) {
      const key = typeof req === "string" ? req : req.url;
      store.set(key, res.clone());
    },
    async delete(req) {
      const key = typeof req === "string" ? req : req.url;
      return store.delete(key);
    },
  };
}

function makeFakeDB(initialRows = {}) {
  const rows = new Map(Object.entries(initialRows));
  const queries = [];
  let delayMs = 0;

  return {
    rows,
    queries,
    setDelay(ms) {
      delayMs = ms;
    },
    prepare(sql) {
      return {
        bind(...args) {
          return {
            async first() {
              queries.push({ sql, args });
              if (delayMs > 0) await new Promise((r) => setTimeout(r, delayMs));
              const row = rows.get(args[0]);
              if (!row) return null;
              if (sql.includes("byte_len")) {
                return {
                  updated_at: row.updated_at,
                  byte_len: Buffer.byteLength(row.body, "utf8"),
                };
              }
              return { body: row.body, updated_at: row.updated_at };
            },
            async run() {
              queries.push({ sql, args });
              const [name, body, updated_at] = args;
              rows.set(name, { body, updated_at });
              return { success: true };
            },
          };
        },
      };
    },
  };
}

function makeCtx() {
  const pending = [];
  return {
    waitUntil(p) {
      pending.push(p);
    },
    async flush() {
      await Promise.all(pending);
    },
  };
}

describe("fastz-status worker caching & HEAD handling (F-98)", () => {
  let edgeCache;
  let db;
  let env;

  beforeEach(() => {
    _resetCacheForTests();
    edgeCache = makeFakeEdgeCache();
    globalThis.caches = { default: edgeCache };
    db = makeFakeDB({
      "status.json": {
        body: JSON.stringify({ label: "São Paulo", ok: true }),
        updated_at: "2026-12-17T09:00:00.000Z",
      },
    });
    env = {
      DB: db,
      PUSH_TOKEN: "test-secret-token",
      ASSETS: { fetch: async () => new Response("asset", { status: 200 }) },
    };
  });

  it("caches GET responses in edge cache and ignores query strings", async () => {
    const ctx1 = makeCtx();
    const r1 = await worker.fetch(new Request("https://status.fastz.cash/data/status.json"), env, ctx1);
    await ctx1.flush();
    assert.equal(r1.status, 200);
    assert.equal(db.queries.length, 1);
    assert.match(r1.headers.get("cache-control"), /max-age=15/);
    assert.equal(r1.headers.get("etag"), '"2026-12-17T09:00:00.000Z"');

    // Second request with cache-busting query string must hit edge cache, not D1.
    const r2 = await worker.fetch(new Request("https://status.fastz.cash/data/status.json?bust=12345"), env, makeCtx());
    assert.equal(r2.status, 200);
    assert.equal(await r2.text(), JSON.stringify({ label: "São Paulo", ok: true }));
    assert.equal(db.queries.length, 1);
  });

  it("serves HEAD from metadata-only query on cold miss and caches across isolates", async () => {
    const ctx1 = makeCtx();
    const r1 = await worker.fetch(new Request("https://status.fastz.cash/data/status.json", { method: "HEAD" }), env, ctx1);
    await ctx1.flush();
    assert.equal(r1.status, 200);
    assert.equal(await r1.text(), "");
    assert.equal(db.queries.length, 1);
    assert.doesNotMatch(db.queries[0].sql, /SELECT body/i);
    assert.match(db.queries[0].sql, /length\(CAST\(body AS BLOB\)\)/i);
    assert.equal(
      Number(r1.headers.get("content-length")),
      Buffer.byteLength(JSON.stringify({ label: "São Paulo", ok: true }), "utf8"),
    );

    // Simulate a fresh isolate (clear memCache) — HEAD still hits PoP edge cache with zero D1 reads.
    _resetCacheForTests();
    const r2 = await worker.fetch(
      new Request("https://status.fastz.cash/data/status.json?x=1", {
        method: "HEAD",
        headers: { "cache-control": "no-cache" },
      }),
      env,
      makeCtx(),
    );
    assert.equal(r2.status, 200);
    assert.equal(await r2.text(), "");
    assert.equal(db.queries.length, 1);
  });

  it("serves HEAD from edge cache with zero D1 reads after GET populates cache", async () => {
    const ctx = makeCtx();
    await worker.fetch(new Request("https://status.fastz.cash/data/status.json"), env, ctx);
    await ctx.flush();
    assert.equal(db.queries.length, 1);

    // Simulate a fresh isolate (clear memCache) while edge cache stays warm.
    _resetCacheForTests();
    const rHead = await worker.fetch(new Request("https://status.fastz.cash/data/status.json", { method: "HEAD" }), env, makeCtx());
    assert.equal(rHead.status, 200);
    assert.equal(await rHead.text(), "");
    assert.equal(db.queries.length, 1);
  });

  it("coalesces concurrent cold GET requests into a single D1 read", async () => {
    db.setDelay(25);
    const ctx = makeCtx();
    const responses = await Promise.all(
      Array.from({ length: 12 }, (_, i) =>
        worker.fetch(new Request(`https://status.fastz.cash/data/status.json?req=${i}`), env, ctx),
      ),
    );
    await ctx.flush();
    assert.equal(db.queries.length, 1);
    for (const r of responses) {
      assert.equal(r.status, 200);
      assert.equal(await r.text(), JSON.stringify({ label: "São Paulo", ok: true }));
    }
  });

  it("returns 304 Not Modified when If-None-Match matches ETag", async () => {
    const ctx = makeCtx();
    await worker.fetch(new Request("https://status.fastz.cash/data/status.json"), env, ctx);
    await ctx.flush();

    const r304 = await worker.fetch(
      new Request("https://status.fastz.cash/data/status.json", {
        headers: { "if-none-match": '"2026-12-17T09:00:00.000Z"' },
      }),
      env,
      makeCtx(),
    );
    assert.equal(r304.status, 304);
    assert.equal(await r304.text(), "");
    assert.equal(db.queries.length, 1);
  });

  it("invalidates both edge and isolate cache on authenticated PUT", async () => {
    const ctx1 = makeCtx();
    await worker.fetch(new Request("https://status.fastz.cash/data/status.json"), env, ctx1);
    await ctx1.flush();
    assert.equal(edgeCache.store.size, 1);

    const ctxPut = makeCtx();
    const updated = JSON.stringify({ ok: true, regions: 22 });
    const putResp = await worker.fetch(
      new Request("https://status.fastz.cash/data/status.json", {
        method: "PUT",
        headers: { authorization: "Bearer test-secret-token" },
        body: updated,
      }),
      env,
      ctxPut,
    );
    await ctxPut.flush();
    assert.equal(putResp.status, 204);
    assert.equal(edgeCache.store.size, 0);

    const ctx2 = makeCtx();
    const rAfter = await worker.fetch(new Request("https://status.fastz.cash/data/status.json"), env, ctx2);
    await ctx2.flush();
    assert.equal(rAfter.status, 200);
    assert.equal(await rAfter.text(), updated);
  });

  it("rejects unauthorized PUT and oversized UTF-8 payloads", async () => {
    const unauth = await worker.fetch(
      new Request("https://status.fastz.cash/data/status.json", { method: "PUT", body: "{}" }),
      env,
      makeCtx(),
    );
    assert.equal(unauth.status, 401);

    // 4-byte emoji repeated 400k times = 1.6 MB UTF-8 (exceeds 1.5 MB byte limit).
    const big = JSON.stringify({ s: "🚀".repeat(400_000) });
    const tooLarge = await worker.fetch(
      new Request("https://status.fastz.cash/data/status.json", {
        method: "PUT",
        headers: { authorization: "Bearer test-secret-token" },
        body: big,
      }),
      env,
      makeCtx(),
    );
    assert.equal(tooLarge.status, 413);
  });

  it("caches 404 responses briefly and clears them on PUT", async () => {
    const ctx1 = makeCtx();
    const r1 = await worker.fetch(new Request("https://status.fastz.cash/data/history.json"), env, ctx1);
    await ctx1.flush();
    assert.equal(r1.status, 404);
    assert.equal(db.queries.length, 1);

    const r2 = await worker.fetch(new Request("https://status.fastz.cash/data/history.json?bust=1"), env, makeCtx());
    assert.equal(r2.status, 404);
    assert.equal(db.queries.length, 1);

    const ctxPut = makeCtx();
    const putResp = await worker.fetch(
      new Request("https://status.fastz.cash/data/history.json", {
        method: "PUT",
        headers: { authorization: "Bearer test-secret-token" },
        body: JSON.stringify({ days: [] }),
      }),
      env,
      ctxPut,
    );
    await ctxPut.flush();
    assert.equal(putResp.status, 204);

    const ctx2 = makeCtx();
    const r3 = await worker.fetch(new Request("https://status.fastz.cash/data/history.json"), env, ctx2);
    await ctx2.flush();
    assert.equal(r3.status, 200);
    assert.equal(await r3.text(), JSON.stringify({ days: [] }));
  });
});
