"""Trustee coverage from issuers' own filings: the ``issuer_filings`` sandbox job.

Debt-listed NBFCs disclose key ratios with their results under SEBI LODR
Regulation 52(4), usually for the current period and a prior comparative
period. This job reads filings whose URLs a person supplies, pulls those
ratios with ``parse_ratio_disclosure`` and turns them into watchlist history
records with ``to_comparatives``. Every record carries the filing's URL,
SHA-256 and retrieval time, and stays ``unreviewed`` until a person checks it.

The manifest (``data/issuer_manifest.json``) lists the issuers that need this
and keeps ``source_url`` null with status ``needs_source`` until the owner or
a reviewer supplies a filing URL. Nothing is filled from memory.

Example (the URL must be the real filing, supplied by a reviewer)::

    python -m financial_evidence.e2b show issuer_filings \\
      --param 'filings=[{"entity": "hdb-financial-services", "url": "https://...", "scope": "standalone"}]'
"""

from __future__ import annotations

import json
import re
from datetime import date
from importlib.resources import files
from typing import Any
from urllib.parse import urlsplit

from .issuer_parsing import (
    METRICS,
    PARSER_VERSION,
    SCOPES,
    classify_label,
    html_to_text,
    parse_number,
    parse_ratio_disclosure,
    pdf_to_text,
    sniff_format,
    to_comparatives,
)
from .jobs import REGISTRY, SLUG, register
from .runner import HOST, SandboxJob

__all__ = [
    "FORMATS", "MAX_FILINGS", "METRICS", "PARSER_VERSION", "PYPDF_PIN", "SCOPES", "classify_label",
    "clean_filings", "html_to_text", "issuer_filings", "issuers_by_slug", "load_manifest", "parse_number",
    "parse_ratio_disclosure", "parser_source", "pdf_to_text", "sniff_format", "to_comparatives",
]

MAX_FILINGS = 12
FORMATS = ("pdf", "html")
# Exact pin, installed in the sandbox only when a PDF filing is declared.
PYPDF_PIN = "pypdf==7.3.1"
FILING_KEYS = frozenset({"entity", "url", "scope", "format", "period_hint"})
HINT_LABEL = re.compile(r"^[A-Za-z0-9 .,/'-]{1,40}$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ---------------------------------------------------------------- manifest

def load_manifest() -> dict[str, Any]:
    """The packaged issuer manifest (names, identifiers where supplied, scope, source status)."""
    text = files(__package__).joinpath("data").joinpath("issuer_manifest.json").read_text(encoding="utf-8")
    return json.loads(text)


def issuers_by_slug() -> dict[str, dict[str, Any]]:
    return {item["slug"]: item for item in load_manifest()["issuers"]}


# ---------------------------------------------------------------- parameters

def _clean_url(url: Any) -> tuple[str, str]:
    if not isinstance(url, str) or not url or len(url) > 2048:
        raise ValueError("each filing needs a url (a string of at most 2048 characters)")
    if any(char.isspace() or ord(char) < 32 for char in url):
        raise ValueError(f"url must not contain spaces or control characters: {url!r}")
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise ValueError(f"filing urls must be https: {url!r}")
    if parts.username or parts.password:
        raise ValueError("filing urls must not carry a user name or password")
    try:
        port = parts.port
    except ValueError:
        raise ValueError(f"not a valid port in {url!r}") from None
    if port not in (None, 443):
        raise ValueError(f"filing urls must use the default https port: {url!r}")
    host = parts.hostname or ""
    if not HOST.match(host):
        raise ValueError(f"not a plain public host name: {host!r}")
    return url, host


def _infer_format(url: str, declared: Any) -> str:
    if declared is not None:
        if declared not in FORMATS:
            raise ValueError(f"format must be one of {FORMATS}")
        return declared
    path = urlsplit(url).path.lower()
    if path.endswith(".pdf"):
        return "pdf"
    if path.endswith((".htm", ".html", ".xhtml")):
        return "html"
    raise ValueError(f"cannot tell whether {url!r} is a PDF or HTML page; add \"format\": \"pdf\" or \"html\"")


def _clean_hint(hint: Any):
    if hint is None:
        return None
    if isinstance(hint, dict):
        unknown = set(hint) - {"current", "prior"}
        if unknown or not hint:
            raise ValueError("period_hint as a mapping takes only current and prior")
        cleaned = {}
        for role in ("current", "prior"):
            if role in hint:
                value = hint[role]
                if not isinstance(value, str) or not ISO_DATE.match(value):
                    raise ValueError("period_hint dates must be YYYY-MM-DD")
                date.fromisoformat(value)  # rejects impossible dates
                cleaned[role] = value
        return cleaned
    if isinstance(hint, (list, tuple)):
        if not 1 <= len(hint) <= 8 or not all(isinstance(item, str) and HINT_LABEL.match(item) for item in hint):
            raise ValueError("period_hint as a list takes 1 to 8 short column labels")
        return list(hint)
    raise ValueError("period_hint must be a list of column labels or {\"current\": ..., \"prior\": ...}")


def clean_filings(filings: Any) -> list[dict[str, Any]]:
    """Validate the filings a person supplied, before any code exists."""
    if isinstance(filings, str):
        try:
            filings = json.loads(filings)
        except json.JSONDecodeError:
            raise ValueError("filings must be JSON: a list of {entity, url, scope}") from None
    if isinstance(filings, dict):
        filings = [filings]
    if not isinstance(filings, (list, tuple)) or not filings:
        raise ValueError("give at least one filing as {entity, url, scope}")
    if len(filings) > MAX_FILINGS:
        raise ValueError(f"at most {MAX_FILINGS} filings per run")
    manifest = issuers_by_slug()
    cleaned: list[dict[str, Any]] = []
    seen = set()
    for filing in filings:
        if not isinstance(filing, dict):
            raise ValueError("each filing must be an object {entity, url, scope}")
        unknown = set(filing) - FILING_KEYS
        if unknown:
            raise ValueError(f"a filing does not take {sorted(unknown)}")
        entity = str(filing.get("entity") or "").strip().lower()
        if not SLUG.match(entity):
            raise ValueError(f"entity must be a plain slug like hdb-financial-services: {filing.get('entity')!r}")
        url, host = _clean_url(filing.get("url"))
        scope = filing.get("scope") or (manifest.get(entity) or {}).get("statement_scope")
        if scope not in SCOPES:
            raise ValueError(f"scope must be one of {SCOPES} for {entity}")
        item = {"entity": entity, "url": url, "host": host, "scope": scope,
                "format": _infer_format(url, filing.get("format"))}
        hint = _clean_hint(filing.get("period_hint"))
        if hint is not None:
            item["period_hint"] = hint
        key = (entity, url, scope)
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(item)
    return cleaned


# ---------------------------------------------------------------- job

def parser_source() -> str:
    """The exact parser source that runs in the sandbox (covered by the job's code SHA-256)."""
    source = files(__package__).joinpath("issuer_parsing.py").read_text(encoding="utf-8")
    if "from __future__" in source:
        raise RuntimeError("issuer_parsing.py must not use __future__ imports: it runs after the job prelude")
    return source


ISSUER_FILINGS = r'''
import hashlib

results = []
records = []
for filing in PARAMS["filings"]:
    item = {key: filing.get(key) for key in ("entity", "url", "scope", "format")}
    item["issuer"] = PARAMS["issuers"].get(filing["entity"])
    try:
        body, receipt = fetch(filing["url"], accept="application/pdf, text/html;q=0.9, */*;q=0.5", timeout=60)
        item["receipt"] = receipt
        kind = sniff_format(body)
        if filing["format"] == "pdf":
            if kind != "pdf":
                raise ValueError("declared as a PDF but the response is not a PDF")
            text, item["pages"] = pdf_to_text(body)
        else:
            if kind == "pdf":
                raise ValueError("the response is a PDF; declare format pdf so the pinned pypdf is installed")
            text = html_to_text(body)
        parsed = parse_ratio_disclosure(text, period_hint=filing.get("period_hint"))
        found = to_comparatives(parsed["rows"], filing["entity"], filing["scope"], source=receipt)
        item.update({
            "status": "ok" if found else "no_ratio_rows",
            "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "text_chars": len(text),
            "parser": parsed["parser"],
            "headers": parsed["headers"],
            "rows": parsed["rows"],
            "unparsed": parsed["unparsed"],
            "rows_other_scope": sum(1 for row in parsed["rows"]
                                    if row.get("section_scope") not in (None, filing["scope"])),
            "comparatives": found,
        })
        records.extend(found)
    except Exception as exc:  # keep the gap visible, never fill it
        item.update({"status": "unavailable", "error": type(exc).__name__,
                     "http_status": getattr(exc, "code", None),
                     "detail": str(exc)[:200] if isinstance(exc, (ValueError, PermissionError)) else None})
    results.append(item)
emit({
    "filings": results,
    "comparatives": records,
    "summary": {
        "filings": len(results),
        "ok": sum(1 for item in results if item["status"] == "ok"),
        "records": len(records),
        "conflicts": sum(1 for record in records if record.get("conflict")),
        "unparsed_lines": sum(len(item.get("unparsed") or ()) for item in results),
    },
    "review_status": "unreviewed",
})
'''


@register(
    "issuer_filings",
    "Key ratios (CRAR, GNPA/NNPA or Stage 3, LCR, PCR) read from issuers' own results filings, "
    "current and prior columns, one receipt per filing. Filing URLs are supplied by a reviewer.",
    {"filings": "json"},
)
def issuer_filings(filings: Any) -> SandboxJob:
    cleaned = clean_filings(filings)
    manifest = issuers_by_slug()
    issuers = {
        item["entity"]: {key: manifest[item["entity"]].get(key) for key in ("name", "ontology_id", "cin", "lei")}
        for item in cleaned if item["entity"] in manifest
    }
    hosts = tuple(sorted({item["host"] for item in cleaned}))
    params = {"filings": [{key: value for key, value in item.items() if key != "host"} for item in cleaned],
              "issuers": issuers}
    return SandboxJob(
        name="issuer_filings",
        body=parser_source() + "\n\n" + ISSUER_FILINGS,
        params=params,
        hosts=hosts,
        packages=(PYPDF_PIN,) if any(item["format"] == "pdf" for item in cleaned) else (),
        timeout=900,
        description=REGISTRY["issuer_filings"].description,
    )
