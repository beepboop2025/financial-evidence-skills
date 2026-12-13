# Hosted NoiseFloor client kit

Use the central service at `https://agents.seiche.info/v1/noisefloor`. Import the Postman or Bruno collection,
use the OpenAPI schema, or run the standard-library Python client:

```sh
python hosted_review.py spectral us-dollar-overnight-rates.json --synthetic --output review.json
python hosted_review.py dyson dyson.json --synthetic --output reference.json
```

The spectral sample is a published panel: the daily volume-weighted medians of
SOFR, TGCR, BGCR, EFFR and OBFR. Source: Federal Reserve Bank of New York. It
was read through Seiche's public rate API (https://api.seiche.info/api/v2/rates)
on 2026-12-13T12:07:52Z and covers observations from 2026-05-26 to 2026-12-10,
as published; missing dates stay missing. Seiche marks every series as
redistributable. The Dyson request is a synthetic reference, not market data.

`--synthetic` and the collections' `X-Financial-Evidence-Traffic-Class: synthetic`
header label sample runs in the server's demand metrics. They describe the
traffic, not the data. For your own permitted input, select one JSON request
and omit `--synthetic`; in a collection, remove that header or change it to
unverified. The client sends that selected JSON to our server; no data is
fetched from your files unless you supply its path. The server counts operation
demand and outcomes; private request bodies and arbitrary text are not stored in
demand metrics. Inspect the [current privacy notice](https://agents.seiche.info/privacy).

An unavailable service remains an error. This client has no local assessment
or native-origin fallback. Outputs preserve source clocks, gaps and research
limits. No operation authorizes a trade or establishes predictive performance.

The hosted schema is pinned to NoiseFloor 0.4.3 and its
[verified deployment receipt](../../distribution/noisefloor-hosted-0.4.3.json).
The [0.4.0 archive](../noisefloor/) retains its offline implementation; its
example panel was replaced on 13 December 2026. This kit reuses its requests.
The 0.4.3 release adds ten typed MCP output contracts; numerical results match
the previous 0.4.2 package across the accepted same-platform checks.
MCP: https://agents.seiche.info/products/noisefloor/mcp
