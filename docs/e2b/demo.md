# Public demo (job `demo`, `site/demo/`, Cloudflare proxy)

Three pieces, none of them deployed:

1. The `demo` job builds review packets for three names and emits one compact
   JSON document for a page.
2. `site/demo/index.html` is a static page (plain HTML, CSS and a small inline
   script; no build step, no external scripts) that renders that document.
3. `integrations/cloudflare/demo-worker.js` is an optional read-only proxy that
   lets the page read live LiquiLens records without any key in the browser.

## The three names (owner to confirm)

The default slugs are a proposal:

- `muthoot-finance` (came back `covered` by the review packet on 12 December 2026)
- `manappuram-finance` (came back `not_covered`)
- `kalupur-commercial-co-operative-bank` (Kalupur Commercial Co-op Bank came
  back `not_covered`; this exact slug has not been confirmed)

The owner confirms the slugs before any live run. They are a job parameter
(`--param slugs=a,b,c`) and a `<meta name="liquilens-slugs">` tag on the page.

## The job

```sh
python -m financial_evidence.e2b show demo
E2B_API_KEY=... python -m financial_evidence.e2b run demo --out site/demo/run.json
```

It takes the same `packet_url` parameter as `review_packet` (see
[review-packet.md](review-packet.md)). The page document looks like this:

```json
{
  "schema": "financial-evidence.demo-page.v1",
  "generated_utc": "...",
  "sample": false,
  "banner": null,
  "disclaimer": "Human-review handoff of cited public evidence. ...",
  "api_base": "https://api.liquilens.in",
  "institutions": [
    {"slug": "...", "name": "...", "period_end": "...", "review_packet": "covered | not_covered | unknown | ...",
     "review_packet_note": "...", "monitor": "...",
     "metrics": [{"metric": "gnpa_pct", "label": "Gross NPA ratio", "value": null, "unit": "percent",
                  "status": "...", "as_of": "...", "source": "https://..."}],
     "gap_count": 4, "gaps": ["first three gaps as one line each"],
     "receipts": [{"url": "https://...", "sha256": "...", "retrieved_utc": "..."}]}
  ]
}
```

The metrics are always the same four (GNPA, NNPA, CRAR, CASA). A value
appears only with status `observed`; otherwise it is `null` and the status
says why. `demo.validate_demo()` checks this shape.

## The page

```sh
cd site/demo && python3 -m http.server 8000   # then open http://localhost:8000/
```

- By default it loads `sample.json`, shows a yellow "Sample, not live" banner,
  and renders three placeholder institutions with fake round values,
  `example.invalid` sources and all-zero hashes.
- `?data=run.json` loads another file from the same folder. It accepts either
  the bare page document or a whole run envelope from `--out`. File names are
  limited to lower-case letters, digits and hyphens plus `.json`.
- Every value is written with `textContent`; no upstream text becomes HTML.
  Sources are links only when they are real https URLs.
- A Content-Security-Policy meta tag allows only the page's own inline script
  and style (pinned by SHA-256) and same-origin reads. After editing the
  script or style, update the two hashes; `tests/test_e2b_review_demo_census.py`
  fails until they match.
- Accessibility: language set, skip link, a live status region for the
  banner, one heading per institution, tables with captions and header
  scopes, visible focus outlines, and colour never carries meaning alone.

`sample.json` is generated, not hand-written:

```sh
PYTHONPATH=src python3 -c "from financial_evidence.e2b.demo import sample_json; print(sample_json(), end='')" > site/demo/sample.json
```

## Live mode through the proxy (optional)

Live mode is off while `<meta name="liquilens-proxy" content="">` is empty.
To turn it on, route the worker on the page's own origin (for example under
`/liquilens/`) and set that prefix in the meta tag. The page then reads each
institution record through the proxy, hashes the bytes in the browser for its
receipt, and shows the four ratios. Live mode does not read the review packet
or the monitor, so it shows them as `not read`; the `demo` job is the full
path. If every live read fails, the page falls back to the sample and says so.

## The worker

- GET only (anything else gets 405).
- Allowlist of three upstream routes on `https://api.liquilens.in`:
  `/api/experimental/v1/banking/institutions/<slug>`,
  `/api/experimental/v1/banking/monitoring/watchlist?slugs=` (one to five
  distinct slugs, no other query) and `/api/failure-radar/board` (no query).
  Everything else gets 404.
- Sends only `Accept` and `User-Agent` upstream; the caller's cookies,
  authorization and other headers are dropped, and upstream cookies are not
  passed back. No key exists anywhere in the flow.
- Refuses upstream redirects, non-JSON replies and bodies over 2 MB (502).
- Caches 200 replies at the edge for `CACHE_SECONDS` (default 300). Error
  replies pass through with `no-store`.
- Sends a CORS header only when `ALLOW_ORIGIN` is one exact https origin.

```sh
node --test tests/e2b_demo.test.mjs    # worker allowlist, caching and the page script, offline
cp integrations/cloudflare/wrangler.toml.example integrations/cloudflare/wrangler.toml
```

## Needs the owner

- Confirm the three slugs, the Kalupur slug in particular.
- Decide where the page lives, then fill in the worker route in
  `wrangler.toml` and deploy. Nothing here has been deployed.
- Optionally supply the review packet's REST route as `packet_url`.
