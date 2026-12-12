// Offline tests for the demo proxy worker and the demo page script.
// Run: node --test tests/e2b_demo.test.mjs   (no network, no Cloudflare account)
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { webcrypto } from "node:crypto";

import { allowedUpstream, handle, MAX_BYTES } from "../integrations/cloudflare/demo-worker.js";

const ROOT = new URL("../", import.meta.url);
const BASE = "https://demo.example/liquilens";

test("allowlist admits only the three public routes", () => {
  assert.equal(allowedUpstream(`${BASE}/api/experimental/v1/banking/institutions/muthoot-finance`),
    "https://api.liquilens.in/api/experimental/v1/banking/institutions/muthoot-finance");
  assert.equal(allowedUpstream(`${BASE}/api/failure-radar/board`), "https://api.liquilens.in/api/failure-radar/board");
  assert.equal(allowedUpstream(`${BASE}/api/experimental/v1/banking/monitoring/watchlist?slugs=a-1,b-2`),
    "https://api.liquilens.in/api/experimental/v1/banking/monitoring/watchlist?slugs=a-1%2Cb-2");
  for (const bad of [
    `${BASE}/mcp`,
    `${BASE}/api/openapi.json`,
    `${BASE}/api/failure-radar/board?x=1`,
    `${BASE}/api/failure-radar/institution/esaf-sfb`,
    `${BASE}/api/experimental/v1/banking/institutions/Muthoot`,
    `${BASE}/api/experimental/v1/banking/institutions/a%2Fb`,
    `${BASE}/api/experimental/v1/banking/institutions/muthoot-finance/extra`,
    `${BASE}/api/experimental/v1/banking/monitoring/watchlist`,
    `${BASE}/api/experimental/v1/banking/monitoring/watchlist?slugs=a-1,a-1`,
    `${BASE}/api/experimental/v1/banking/monitoring/watchlist?slugs=a-1&slugs=b-2`,
    `${BASE}/api/experimental/v1/banking/monitoring/watchlist?slugs=a-1&as_of=2026-01-01`,
    `${BASE}/api/experimental/v1/banking/monitoring/watchlist?slugs=a1,b1,c1,d1,e1,f1`,
    "https://demo.example/api/failure-radar/board",
    `${BASE}/../api/failure-radar/board`,
    "not a url",
  ]) {
    assert.equal(allowedUpstream(bad), null, bad);
  }
  assert.equal(allowedUpstream("https://demo.example/api/failure-radar/board", ""), "https://api.liquilens.in/api/failure-radar/board");
});

function fakeCache() {
  const store = new Map();
  return {
    store,
    async match(request) { const hit = store.get(request.url); return hit ? hit.clone() : undefined; },
    async put(request, response) { store.set(request.url, response); },
  };
}

function upstream(body, { status = 200, type = "application/json", headers = {} } = {}) {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, init });
    return new Response(typeof body === "string" ? body : JSON.stringify(body),
      { status, headers: { "Content-Type": type, "Set-Cookie": "session=upstream", ...headers } });
  };
  return { calls, fetchImpl };
}

test("GET only, unknown routes refused", async () => {
  const { calls, fetchImpl } = upstream({ ok: true });
  const post = await handle(new Request(`${BASE}/api/failure-radar/board`, { method: "POST", body: "{}" }), {}, undefined,
    { fetch: fetchImpl, cache: null });
  assert.equal(post.status, 405);
  assert.equal(post.headers.get("Allow"), "GET");
  const other = await handle(new Request(`${BASE}/mcp`), {}, undefined, { fetch: fetchImpl, cache: null });
  assert.equal(other.status, 404);
  assert.equal(calls.length, 0);
});

test("forwards no caller headers, strips cookies, caches 200s", async () => {
  const { calls, fetchImpl } = upstream({ name: "Fake Bank" });
  const cache = fakeCache();
  const request = new Request(`${BASE}/api/failure-radar/board`,
    { headers: { Authorization: "Bearer caller-secret", Cookie: "a=b", "X-Api-Key": "k" } });
  const first = await handle(request, { CACHE_SECONDS: "120" }, undefined, { fetch: fetchImpl, cache });
  assert.equal(first.status, 200);
  assert.deepEqual(await first.json(), { name: "Fake Bank" });
  assert.equal(first.headers.get("Cache-Control"), "public, max-age=120");
  assert.equal(first.headers.get("Set-Cookie"), null);
  assert.equal(first.headers.get("Access-Control-Allow-Origin"), null);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://api.liquilens.in/api/failure-radar/board");
  assert.equal(calls[0].init.redirect, "manual");
  assert.deepEqual(Object.keys(calls[0].init.headers).sort(), ["Accept", "User-Agent"]);
  const second = await handle(new Request(`${BASE}/api/failure-radar/board`), {}, undefined, { fetch: fetchImpl, cache });
  assert.equal(second.status, 200);
  assert.equal(calls.length, 1, "second read comes from the cache");
});

test("upstream errors pass through uncached; bad upstream replies become 502", async () => {
  const cache = fakeCache();
  const missing = upstream({ status: "not_covered" }, { status: 404 });
  const reply = await handle(new Request(`${BASE}/api/experimental/v1/banking/institutions/no-such-bank`), {}, undefined,
    { fetch: missing.fetchImpl, cache });
  assert.equal(reply.status, 404);
  assert.equal(reply.headers.get("Cache-Control"), "no-store");
  assert.equal(cache.store.size, 0);
  for (const [body, options] of [["<html>", { type: "text/html" }], ["", { status: 302, headers: { Location: "https://x.example" } }],
    ["{}", { headers: { "Content-Length": String(MAX_BYTES + 1) } }]]) {
    const { fetchImpl } = upstream(body, options);
    const bad = await handle(new Request(`${BASE}/api/failure-radar/board`), {}, undefined, { fetch: fetchImpl, cache: null });
    assert.equal(bad.status, 502);
  }
  const down = await handle(new Request(`${BASE}/api/failure-radar/board`), {}, undefined,
    { fetch: async () => { throw new TypeError("network"); }, cache: null });
  assert.equal(down.status, 502);
});

test("CORS header only for one exact https origin", async () => {
  const { fetchImpl } = upstream({});
  const good = await handle(new Request(`${BASE}/api/failure-radar/board`), { ALLOW_ORIGIN: "https://demo.example" }, undefined,
    { fetch: fetchImpl, cache: null });
  assert.equal(good.headers.get("Access-Control-Allow-Origin"), "https://demo.example");
  const wild = await handle(new Request(`${BASE}/api/failure-radar/board`), { ALLOW_ORIGIN: "*" }, undefined,
    { fetch: fetchImpl, cache: null });
  assert.equal(wild.headers.get("Access-Control-Allow-Origin"), null);
});

// ---- page script -----------------------------------------------------------

const html = readFileSync(new URL("site/demo/index.html", ROOT), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const sample = JSON.parse(readFileSync(new URL("site/demo/sample.json", ROOT), "utf8"));

class FakeNode {
  constructor(tag) { this.tagName = tag; this.children = []; this.text = ""; this.className = ""; this.attributes = {}; }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map((child) => child.textContent).join(" "); }
  appendChild(child) { this.children.push(child); return child; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  findAll(tag) { return this.children.flatMap((child) => [...(child.tagName === tag ? [child] : []), ...child.findAll(tag)]); }
}

async function runPage({ search = "", proxy = "", files = {}, live = null }) {
  const nodes = Object.fromEntries(["banner", "meta", "institutions", "disclaimer"].map((id) => [id, new FakeNode("div")]));
  const metas = { "liquilens-proxy": proxy, "liquilens-slugs": "sample-one,sample-two,Bad Slug" };
  const fetched = [];
  const fetchImpl = async (url) => {
    fetched.push(url);
    if (live && url.startsWith(proxy)) return live(url);
    if (url in files) return new Response(JSON.stringify(files[url]), { status: 200, headers: { "Content-Type": "application/json" } });
    return new Response("{}", { status: 404 });
  };
  const context = {
    window: { location: { search }, crypto: webcrypto },
    document: {
      getElementById: (id) => nodes[id],
      createElement: (tag) => new FakeNode(tag),
      querySelector: (selector) => {
        const name = selector.match(/name="([^"]+)"/)[1];
        return { getAttribute: () => metas[name] };
      },
    },
    fetch: fetchImpl, URL, URLSearchParams, TextDecoder, Promise, Array, isFinite, String, Math, JSON, Date,
  };
  vm.runInNewContext(script, context);
  // The script ends by setting the banner; wait for that (hashing runs off the main thread).
  const deadline = Date.now() + 5000;
  while (!nodes.banner.textContent && Date.now() < deadline) await new Promise((resolve) => setTimeout(resolve, 5));
  return { nodes, fetched };
}

test("page renders the sample with its banner and never uses innerHTML", async () => {
  assert.ok(!script.includes("innerHTML"));
  assert.ok(!/<script[^>]+src=/i.test(html), "no external scripts");
  const { nodes, fetched } = await runPage({ files: { "sample.json": sample } });
  assert.deepEqual(fetched, ["sample.json"]);
  assert.match(nodes.banner.className, /sample/);
  assert.match(nodes.banner.textContent, /Sample, not live/);
  const sections = nodes.institutions.children;
  assert.equal(sections.length, 3);
  assert.match(sections[0].textContent, /Sample Institution A \(placeholder\)/);
  assert.match(nodes.institutions.textContent, /Not shown \(not disclosed\)/);
  assert.match(nodes.institutions.textContent, /example\.invalid \(placeholder\)/);
  assert.equal(nodes.institutions.findAll("a").length, 0, "placeholder sources are not links");
  assert.match(nodes.disclaimer.textContent, /not a score, a rating/);
});

test("page accepts a saved run envelope and refuses odd file names", async () => {
  const envelope = { schema: "financial-evidence.e2b-run.v1", result: { ...sample, sample: false, banner: null } };
  const run = await runPage({ search: "?data=run.json", files: { "run.json": envelope } });
  assert.deepEqual(run.fetched, ["run.json"]);
  assert.match(run.nodes.banner.textContent, /Saved run output/);
  const odd = await runPage({ search: "?data=../secret.json", files: { "sample.json": sample } });
  assert.deepEqual(odd.fetched, ["sample.json"]);
});

test("live mode reads through the proxy and hashes each record", async () => {
  const record = { name: "Fake Live Bank", period_end: "2026-09-30", sources: ["https://filings.example/q2.pdf"],
    metrics: { gnpa_pct: { value: 2.5, status: "observed", unit: "percent" }, nnpa_pct: { value: 9, status: "withheld" } } };
  const live = async (url) => url.endsWith("sample-one")
    ? new Response(JSON.stringify(record), { status: 200, headers: { "Content-Type": "application/json" } })
    : new Response("{}", { status: 404 });
  const { nodes, fetched } = await runPage({ proxy: "/liquilens", live });
  assert.deepEqual(fetched, ["/liquilens/api/experimental/v1/banking/institutions/sample-one",
    "/liquilens/api/experimental/v1/banking/institutions/sample-two"]);
  assert.match(nodes.banner.textContent, /Live read/);
  const text = nodes.institutions.textContent;
  assert.match(text, /Fake Live Bank/);
  assert.match(text, /2\.5%/);
  assert.match(text, /Not shown \(withheld\)/);
  assert.match(text, /HTTP 404/);
  assert.match(text, /[0-9a-f]{64}/);
  assert.equal(nodes.institutions.findAll("a")[0].href, "https://filings.example/q2.pdf");
});

test("live mode falls back to the sample when every read fails", async () => {
  const { nodes } = await runPage({ proxy: "/liquilens", live: async () => new Response("{}", { status: 503 }),
    files: { "sample.json": sample } });
  assert.match(nodes.banner.className, /sample/);
  assert.match(nodes.banner.textContent, /live read failed/);
});
