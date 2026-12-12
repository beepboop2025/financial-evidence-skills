// Cloudflare Worker: a read-only, cached proxy for the LiquiLens demo page.
//
// It forwards GET requests for three public LiquiLens API routes and nothing
// else. The browser never holds a key: the worker sends no credentials, drops
// the caller's headers and cookies, and strips upstream cookies. Not deployed;
// see docs/e2b/demo.md and wrangler.toml.example.

export const UPSTREAM = "https://api.liquilens.in";
export const DEFAULT_PREFIX = "/liquilens";
export const DEFAULT_CACHE_SECONDS = 300;
export const MAX_BYTES = 2_000_000;
export const MAX_WATCHLIST_SLUGS = 5;

const SLUG = /^[a-z0-9][a-z0-9-]{1,99}$/;

// The allowlist: exact public paths, each with the only query it may carry.
export const ROUTES = [
  { name: "institution", path: /^\/api\/experimental\/v1\/banking\/institutions\/[a-z0-9][a-z0-9-]{1,99}$/, query: [] },
  { name: "watchlist", path: /^\/api\/experimental\/v1\/banking\/monitoring\/watchlist$/, query: ["slugs"] },
  { name: "board", path: /^\/api\/failure-radar\/board$/, query: [] },
];

// Returns the upstream URL for an allowed request path, or null.
export function allowedUpstream(requestUrl, prefix = DEFAULT_PREFIX) {
  let url;
  try {
    url = new URL(requestUrl);
  } catch {
    return null;
  }
  const base = (prefix || "").replace(/\/$/, "");
  if (base && !url.pathname.startsWith(base + "/")) return null;
  const path = url.pathname.slice(base.length);
  if (path.includes("//") || path.includes("..") || path.includes("%")) return null;
  const route = ROUTES.find((item) => item.path.test(path));
  if (!route) return null;
  const keys = [...url.searchParams.keys()];
  if (keys.some((key) => !route.query.includes(key))) return null;
  if (route.name === "watchlist") {
    const values = url.searchParams.getAll("slugs");
    if (values.length !== 1) return null;
    const slugs = values[0].split(",");
    if (!slugs.length || slugs.length > MAX_WATCHLIST_SLUGS || slugs.some((slug) => !SLUG.test(slug))) return null;
    if (new Set(slugs).size !== slugs.length) return null;
    return `${UPSTREAM}${path}?${new URLSearchParams({ slugs: slugs.join(",") })}`;
  }
  return `${UPSTREAM}${path}`;
}

function cacheSeconds(env) {
  const value = Number.parseInt(env && env.CACHE_SECONDS, 10);
  return Number.isFinite(value) && value >= 0 && value <= 86400 ? value : DEFAULT_CACHE_SECONDS;
}

function headersFor(env, extra = {}) {
  const headers = new Headers({
    "Content-Type": "application/json; charset=utf-8",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    ...extra,
  });
  const origin = env && env.ALLOW_ORIGIN;
  if (origin && /^https:\/\/[a-z0-9.-]+(:\d+)?$/.test(origin)) {
    headers.set("Access-Control-Allow-Origin", origin);
    headers.set("Vary", "Origin");
  }
  return headers;
}

function refuse(status, message, env, extra = {}) {
  return new Response(JSON.stringify({ error: message }), { status, headers: headersFor(env, extra) });
}

export async function handle(request, env = {}, ctx = undefined, deps = {}) {
  const fetchImpl = deps.fetch || fetch;
  const cache = deps.cache !== undefined ? deps.cache : (typeof caches !== "undefined" ? caches.default : null);
  if (request.method !== "GET") return refuse(405, "only GET is allowed", env, { Allow: "GET" });
  const upstream = allowedUpstream(request.url, env.PREFIX === undefined ? DEFAULT_PREFIX : env.PREFIX);
  if (!upstream) return refuse(404, "not an allowed LiquiLens route", env);

  const ttl = cacheSeconds(env);
  const cacheKey = new Request(upstream, { method: "GET" });
  if (cache && ttl > 0) {
    const hit = await cache.match(cacheKey);
    if (hit) return hit;
  }

  let reply;
  try {
    reply = await fetchImpl(upstream, {
      method: "GET",
      redirect: "manual",
      headers: { Accept: "application/json", "User-Agent": "LiquiLens-Demo-Proxy/1.0" },
    });
  } catch {
    return refuse(502, "upstream unreachable", env);
  }
  if (reply.status >= 300 && reply.status < 400) return refuse(502, "upstream redirected", env);
  const type = reply.headers.get("Content-Type") || "";
  if (!type.includes("application/json")) return refuse(502, "upstream did not return JSON", env);
  const declared = Number.parseInt(reply.headers.get("Content-Length") || "0", 10);
  if (declared > MAX_BYTES) return refuse(502, "upstream response too large", env);
  const body = await reply.arrayBuffer();
  if (body.byteLength > MAX_BYTES) return refuse(502, "upstream response too large", env);

  const ok = reply.status === 200;
  const response = new Response(body, {
    status: reply.status,
    headers: headersFor(env, { "Cache-Control": ok && ttl > 0 ? `public, max-age=${ttl}` : "no-store" }),
  });
  if (ok && cache && ttl > 0) {
    const stored = cache.put(cacheKey, response.clone());
    if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(stored);
    else await stored;
  }
  return response;
}

export default {
  fetch(request, env, ctx) {
    return handle(request, env, ctx);
  },
};
