# NoiseFloor 0.4.0 research client kit

Import `noisefloor.postman_collection.json` into Postman, open this folder in
Bruno, import `openapi.json` into an OpenAPI client, or run `noisefloor.http`.
The spectral request is a published panel. The Dyson request is a synthetic
reference, not market data.

```
curl -H 'Content-Type: application/json' --data-binary @us-dollar-overnight-rates.json https://api.seiche.info/noisefloor/v1/spectral/assess
curl -H 'Content-Type: application/json' --data-binary @dyson.json https://api.seiche.info/noisefloor/v1/research/dyson
```

## The example panel

`us-dollar-overnight-rates.json` holds the daily volume-weighted medians of
SOFR, TGCR, BGCR, EFFR and OBFR.

- Publisher: Federal Reserve Bank of New York. Attribution: "Source: Federal
  Reserve Bank of New York."
- Read through Seiche's public rate API, https://api.seiche.info/api/v2/rates.
  Each series names its own read in `source.url`. Seiche marks every series
  as redistributable.
- Retrieved 2026-12-13T12:07:52Z. Observations 2026-05-26 to 2026-12-10, as
  published and including any revisions; missing dates stay missing.
- The file is the `request` block of
  https://liquilens.in/agents/correlation/examples/us-dollar-overnight-rates.json,
  with its values unchanged.

Provenance stays in this README and in index.html because NoiseFloor rejects
unknown request fields. The panel describes correlation structure; it is not a
rate forecast and authorizes no credit or trading decision.

Use permitted, non-confidential data on the public endpoint. For private data,
install `noisefloor==0.4.0` and run locally. `spectral_review.py` adapts a complete
retained Financial Evidence table: run `python spectral_review.py --help`.

Keep rights, source dates, knowledge clocks and missingness. Select comparable
metrics; short current snapshots cannot provide a correlation history. The
Marchenko-Pastur band is an asymptotic reference, not a significance test. Dyson
paths are synthetic, not market-calibrated. No tool has execution authority.

## Revision

On 13 December 2026 the six synthetic product panels (`liquilens.json`,
`palimpsest.json`, `riptide.json`, `seiche.json`, `trading_agents.json` and
`undertow.json`) were replaced by this published panel. `openapi.json`,
`spectral_review.py`, `bruno.json` and the Dyson files are unchanged from the
0.4.0 kit. `manifest.json` lists the current file hashes; the
[0.4.0 release receipt](../../distribution/noisefloor-0.4.0.json) pins only the
wheel and sdist.

MCP: https://api.seiche.info/noisefloor/mcp
Workbench: https://liquilens.in/agents/correlation/
Methods: https://github.com/beepboop2025/noisefloor/blob/v0.4.0/docs/SPECTRAL_RISK.md
