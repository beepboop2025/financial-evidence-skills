#!/usr/bin/env python3
"""Derive a reproducible hosted kit without modifying the verified 0.4.0 archive."""
import argparse
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "docs/api/noisefloor"
OUT = ROOT / "docs/api/noisefloor-hosted"
BASE = "https://agents.seiche.info/v1/noisefloor"
NATIVE = "https://api.seiche.info/noisefloor"
RELEASE = ROOT / "docs/distribution/noisefloor-hosted-0.4.3.json"


def assets():
    original = json.loads((ARCHIVE / "manifest.json").read_text())
    for name, digest in original["files"].items():
        if hashlib.sha256((ARCHIVE / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"Archival source differs: {name}")
    selected = ("bruno.json", "dyson.bru", "dyson.json", "noisefloor.http",
                "noisefloor.postman_collection.json", "spectral.bru", "us-dollar-overnight-rates.json")
    result = {name: (ARCHIVE / name).read_text().replace(NATIVE, BASE).encode() for name in selected}
    collection = json.loads(result["noisefloor.postman_collection.json"])
    collection["info"]["name"] = "Hosted NoiseFloor research examples"
    for item in collection["item"]:
        item["request"]["header"].append({"key": "X-Financial-Evidence-Traffic-Class", "value": "synthetic"})
    result["noisefloor.postman_collection.json"] = (json.dumps(collection, indent=2) + "\n").encode()
    for name in ("noisefloor.http", "spectral.bru", "dyson.bru"):
        body = result[name].decode()
        if name.endswith(".http"):
            body = body.replace("Content-Type: application/json", "Content-Type: application/json\nX-Financial-Evidence-Traffic-Class: synthetic")
        else:
            body = body.replace("Content-Type: application/json", "Content-Type: application/json\n  X-Financial-Evidence-Traffic-Class: synthetic")
        result[name] = body.encode()
    release = json.loads(RELEASE.read_text())
    schema_path = RELEASE.parent / release["openapi"]["file"]
    schema_bytes = schema_path.read_bytes()
    if hashlib.sha256(schema_bytes).hexdigest() != release["openapi"]["sha256"]:
        raise ValueError("Hosted schema differs from the verified deployment receipt")
    spec = json.loads(schema_bytes)
    if release["status"] != "verified" or spec["info"]["version"] != release["version"]:
        raise ValueError("Hosted schema release is not verified")
    paths = {"/healthz", "/v1/capabilities", "/v1/market/assess", "/v1/narrative/triage",
             "/v1/spectral/assess", "/v1/research/dyson"}
    spec["paths"] = {path: value for path, value in spec["paths"].items() if path in paths}
    spec["servers"] = [{"url": BASE}]
    spec["info"]["title"] = "Hosted NoiseFloor research API"
    spec["x-hosted-transport"] = {"native_schema_sha256": release["openapi"]["sha256"],
        "source_commit": release["source_commit"], "request_body_retained_in_demand_metrics": False,
        "native_fallback": False, "archive_url": "../noisefloor/"}
    result["openapi.json"] = (json.dumps(spec, indent=2) + "\n").encode()
    result["hosted_review.py"] = (ROOT / "scripts/templates/noisefloor_hosted_client.py").read_bytes()
    result["README.md"] = f'''# Hosted NoiseFloor client kit

Use the central service at `{BASE}`. Import the Postman or Bruno collection,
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

The hosted schema is pinned to NoiseFloor {release['version']} and its
[verified deployment receipt](../../distribution/{RELEASE.name}).
The [0.4.0 archive](../noisefloor/) retains its offline implementation; its
example panel was replaced on 13 December 2026. This kit reuses its requests.
The 0.4.3 release adds ten typed MCP output contracts; numerical results match
the previous 0.4.2 package across the accepted same-platform checks.
MCP: https://agents.seiche.info/products/noisefloor/mcp
'''.encode()
    result["index.html"] = '''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Hosted NoiseFloor client kit</title><link rel="stylesheet" href="../../styles.css"></head><body><main class="section"><p>FREE HOSTED RESEARCH</p><h1>NoiseFloor through the central service.</h1><p>Send your selected observations for correlation, market or narrative research. Explore a separate synthetic Dyson reference, which is not market data.</p><p>The included spectral sample is a published panel: the daily volume-weighted medians of SOFR, TGCR, BGCR, EFFR and OBFR. Source: Federal Reserve Bank of New York. Read through <a href="https://api.seiche.info/api/v2/rates">Seiche's public rate API</a>, retrieved 2026-12-13T12:07:52Z; observations 2026-05-26 to 2026-12-10, as published, with missing dates kept missing.</p><p><a href="noisefloor-hosted-kit.zip">Download the current kit</a> · <a href="README.md">Setup and data handling</a></p><ul><li><a href="noisefloor.postman_collection.json">Postman</a></li><li><a href="openapi.json">OpenAPI</a></li><li><a href="noisefloor.http">HTTP requests</a></li><li><a href="us-dollar-overnight-rates.json">Example panel request</a></li><li><a href="hosted_review.py">Python client</a></li><li><a href="manifest.json">Source and file hashes</a></li></ul><p>Research requests go to our servers. Operation counts remain separate from optional learning or training contributions. Retain source dates, rights and unavailable values; research output grants no trading authority.</p><p><a href="../noisefloor/">Verified 0.4.0 archive</a> · <a href="https://agents.seiche.info/connect">Connect all hosted products</a></p></main></body></html>'''.encode()
    manifest = {"schema": "noisefloor.hosted-client-kit.v1", "version": "2026-12-13",
        "api_base": BASE, "mcp_url": "https://agents.seiche.info/products/noisefloor/mcp",
        "hosted_release": {"version": release["version"], "source_commit": release["source_commit"],
            "native_schema_sha256": release["openapi"]["sha256"],
            "receipt": "../../distribution/" + RELEASE.name},
        "source_archive": {"version": original["version"], "commit": original["source_commit"],
            "manifest_sha256": hashlib.sha256((ARCHIVE / "manifest.json").read_bytes()).hexdigest()},
        "example_traffic": "synthetic", "example_data": original["example_data"], "native_fallback": False,
        "files": {name: hashlib.sha256(body).hexdigest() for name, body in sorted(result.items())}}
    result["manifest.json"] = (json.dumps(manifest, indent=2) + "\n").encode()
    result["SHA256SUMS"] = "".join(f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in sorted(result.items())).encode()
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for name, body in sorted(result.items()):
            info = ZipInfo(name, (2026, 12, 13, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, body)
    result["noisefloor-hosted-kit.zip"] = buffer.getvalue()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = assets()
    for name, body in result.items():
        path = OUT / name
        if args.check:
            if not path.exists() or path.read_bytes() != body:
                raise SystemExit(f"Hosted NoiseFloor asset differs: {name}")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
    # A file the builder no longer produces would still be served; remove it.
    stray = sorted(path.name for path in OUT.iterdir() if path.name not in result)
    if stray:
        raise SystemExit(f"Hosted NoiseFloor files not produced by the builder: {', '.join(stray)}")
    print("Hosted NoiseFloor assets match" if args.check else "Hosted NoiseFloor assets generated")


if __name__ == "__main__":
    main()
