// Serves the page (static files) and the two data files of the collector.
// GET /data/status.json and /data/history.json come from the database.
// The collector writes them with PUT and the token in the secret PUSH_TOKEN.
const UPSERT =
  "INSERT INTO files (name, body, updated_at) VALUES (?1, ?2, ?3) " +
  "ON CONFLICT(name) DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at";
const MAX_BYTES = 1_500_000; // one value in the database must stay below 2 MB

async function sameToken(given, want) {
  const enc = new TextEncoder();
  const [a, b] = await Promise.all([given, want].map((v) => crypto.subtle.digest("SHA-256", enc.encode(v))));
  return crypto.subtle.timingSafeEqual(a, b);
}

export default {
  async fetch(request, env) {
    const m = new URL(request.url).pathname.match(/^\/data\/(status|history)\.json$/);
    if (!m) return env.ASSETS.fetch(request);
    const name = `${m[1]}.json`;

    if (request.method === "PUT") {
      const given = (request.headers.get("authorization") || "").replace(/^Bearer /, "");
      if (!env.PUSH_TOKEN || !(await sameToken(given, env.PUSH_TOKEN))) return new Response("Not allowed\n", { status: 401 });
      const body = await request.text();
      if (body.length > MAX_BYTES) return new Response("Too large\n", { status: 413 });
      try {
        JSON.parse(body);
      } catch {
        return new Response("Not JSON\n", { status: 400 });
      }
      await env.DB.prepare(UPSERT).bind(name, body, new Date().toISOString()).run();
      return new Response(null, { status: 204 });
    }
    if (request.method !== "GET" && request.method !== "HEAD") {
      return new Response("Method not allowed\n", { status: 405, headers: { allow: "GET, HEAD, PUT" } });
    }
    const row = await env.DB.prepare("SELECT body FROM files WHERE name = ?1").bind(name).first();
    if (!row) return new Response("No data yet\n", { status: 404, headers: { "cache-control": "no-store" } });
    return new Response(request.method === "HEAD" ? null : row.body, {
      headers: {
        "content-type": "application/json; charset=utf-8",
        "cache-control": "public, max-age=15",
        "access-control-allow-origin": "*",
        "x-content-type-options": "nosniff",
      },
    });
  },
};
