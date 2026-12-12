"""Upgrade 5: a compact page feed for the public demo (job ``demo``).

The job builds review packets for three names (the same reads and pure
functions as ``review_packet``) and emits one small JSON document that the
static page at ``site/demo/index.html`` renders. ``sample_page()`` builds the
checked-in ``site/demo/sample.json`` from clearly fake placeholder records.

The default slugs are a proposal: the owner confirms them before any live run.
"""

from __future__ import annotations

import json
import re

from . import review_packet as rp
from ._embed import embed
from .review_packet import DISCLAIMER, METRIC_LABELS, clip_text
from .jobs import LIQUILENS_HOST, REGISTRY, register
from .runner import SandboxJob

DEMO_SCHEMA = "financial-evidence.demo-page.v1"
DEFAULT_SLUGS = ("muthoot-finance", "manappuram-finance", "kalupur-commercial-co-operative-bank")
DEMO_METRICS = ("gnpa_pct", "nnpa_pct", "crar_pct", "casa_pct")
DEMO_GAP_EXAMPLES = 3
MAX_INSTITUTIONS = 10
API_BASE = "https://api.liquilens.in"
SAMPLE_BANNER = (
    "Sample, not live. Placeholder institutions and values for page layout only; "
    "they are not any institution's figures."
)
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def gap_line(gap):
    """One short line per gap for the page."""
    where = str(gap.get("area") or "gap") + (" / " + str(gap["field"]) if gap.get("field") else "")
    return clip_text(f"{where}: {gap.get('status') or 'unknown'}. {gap.get('reason') or ''}", 240)


def compact_demo(packets, generated_utc, sample=False, banner=None):
    """Page JSON: per name, coverage, up to four headline ratios with dates and sources, gaps and receipts."""
    institutions = []
    for packet in packets:
        by_name = {row["metric"]: row for row in packet.get("metrics", [])}
        metrics = []
        for name in DEMO_METRICS:
            row = by_name.get(name)
            if row is None:
                metrics.append({"metric": name, "label": METRIC_LABELS.get(name, name), "value": None,
                                "unit": None, "status": "absent_from_record", "as_of": None, "source": None})
            else:
                metrics.append({key: row.get(key) for key in ("metric", "label", "value", "unit", "status", "as_of", "source")})
        gaps = packet.get("gaps", [])
        review = packet["coverage"]["review_packet"]
        institutions.append({
            "slug": packet["slug"],
            "name": packet["identity"].get("name"),
            "period_end": packet["period"].get("period_end"),
            "review_packet": review.get("status"),
            "review_packet_note": review.get("note"),
            "monitor": packet["coverage"]["monitor"].get("status"),
            "metrics": metrics,
            "gap_count": len(gaps),
            "gaps": [gap_line(gap) for gap in gaps[:DEMO_GAP_EXAMPLES]],
            "receipts": [{"url": r.get("url"), "sha256": r.get("sha256"), "retrieved_utc": r.get("retrieved_utc")}
                         for r in packet.get("receipts", [])],
        })
    return {
        "schema": DEMO_SCHEMA,
        "generated_utc": generated_utc,
        "sample": bool(sample),
        "banner": (banner or SAMPLE_BANNER) if sample else None,
        "disclaimer": DISCLAIMER,
        "api_base": API_BASE,
        "institutions": institutions,
    }


def validate_demo(document):
    """Problems with a page document, as plain strings. An empty list means the page can render it."""
    problems = []
    if not isinstance(document, dict) or document.get("schema") != DEMO_SCHEMA:
        return ["schema must be " + DEMO_SCHEMA]
    if document.get("disclaimer") != DISCLAIMER:
        problems.append("disclaimer must be the fixed review-packet disclaimer")
    if not isinstance(document.get("sample"), bool):
        problems.append("sample must be true or false")
    elif document["sample"] and not document.get("banner"):
        problems.append("a sample document needs its banner")
    institutions = document.get("institutions")
    if not isinstance(institutions, list) or not 1 <= len(institutions) <= MAX_INSTITUTIONS:
        return problems + [f"institutions must be a list of 1 to {MAX_INSTITUTIONS}"]
    for index, item in enumerate(institutions):
        where = f"institutions[{index}]"
        if not isinstance(item, dict) or not isinstance(item.get("slug"), str):
            problems.append(where + " needs a slug")
            continue
        for metric in item.get("metrics") or []:
            value = metric.get("value")
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
                problems.append(f"{where} metric {metric.get('metric')} value must be a number or null")
            if value is not None and metric.get("status") != "observed":
                problems.append(f"{where} metric {metric.get('metric')} shows a value without observed status")
        if not isinstance(item.get("gap_count"), int):
            problems.append(where + " gap_count must be a whole number")
        for receipt in item.get("receipts") or []:
            if not HEX64.match(str(receipt.get("sha256") or "")):
                problems.append(f"{where} receipt sha256 must be 64 hex characters")
            if not str(receipt.get("url") or "").startswith("https://"):
                problems.append(f"{where} receipt url must be https")
    return problems


def page_from_envelope(envelope: dict) -> dict:
    """The page document inside a saved ``demo`` run envelope (``run demo --out run.json``)."""
    result = envelope.get("result", envelope)
    problems = validate_demo(result)
    if problems:
        raise ValueError("; ".join(problems))
    return result


SAMPLE_TIME = "2026-12-12T00:00:00+00:00"


def _sample_record(letter: str, values: dict) -> dict:
    return {
        "name": f"Sample Institution {letter} (placeholder)",
        "institution_type": "placeholder",
        "period_end": "2026-09-30",
        "sources": [f"https://example.invalid/placeholder/filing-{letter.lower()}.pdf"],
        "metrics": {name: ({"value": value, "unit": "percent", "status": "observed"} if value is not None
                           else {"value": None, "unit": "percent", "status": "not_disclosed"})
                    for name, value in values.items()},
    }


def _sample_receipt(letter: str, kind: str) -> dict:
    return {"url": f"https://example.invalid/placeholder/{kind}-{letter.lower()}.json", "sha256": "0" * 64,
            "retrieved_utc": SAMPLE_TIME}


def sample_page() -> dict:
    """The checked-in sample feed: fake names, fake round values, all-zero hashes, sample banner."""
    board = {"as_of": "2026-12-01", "rows": [{"slug": "sample-institution-a"}]}
    monitor = {"as_of": "2026-12-10", "rows": [{"slug": "sample-institution-a", "gaps": []},
                                               {"slug": "sample-institution-b", "gaps": [
                                                   {"category": "capital", "field": "cet1_pct", "status": "unavailable",
                                                    "reason": "Placeholder gap for layout."}]}],
               "not_covered": ["sample-institution-c"]}
    packets = [
        rp.assemble_packet("sample-institution-a", SAMPLE_TIME,
                           record=_sample_record("A", {"gnpa_pct": 1.11, "nnpa_pct": 0.22, "crar_pct": 22.22, "casa_pct": 33.33}),
                           monitor=monitor, board=board, packet={"status": "covered"}, packet_requested=True,
                           receipts=[_sample_receipt("A", "record"), _sample_receipt("A", "packet")]),
        rp.assemble_packet("sample-institution-b", SAMPLE_TIME,
                           record=_sample_record("B", {"gnpa_pct": 4.44, "nnpa_pct": 1.11, "crar_pct": None}),
                           monitor=monitor, board=board, packet={"status": "not_covered"}, packet_requested=True,
                           receipts=[_sample_receipt("B", "record"), _sample_receipt("B", "packet")]),
        rp.assemble_packet("sample-institution-c", SAMPLE_TIME, record_error="HTTPError 404",
                           monitor=monitor, board=board, packet={"status": "not_covered"}, packet_requested=True,
                           receipts=[_sample_receipt("C", "packet")]),
    ]
    return compact_demo(packets, SAMPLE_TIME, sample=True)


def sample_json() -> str:
    return json.dumps(sample_page(), indent=2, sort_keys=True) + "\n"


EMBED_CONSTANTS = {"DEMO_SCHEMA": DEMO_SCHEMA, "DEMO_METRICS": DEMO_METRICS, "DEMO_GAP_EXAMPLES": DEMO_GAP_EXAMPLES,
                   "API_BASE": API_BASE, "SAMPLE_BANNER": SAMPLE_BANNER}

DRIVER = rp.READ_HELPER + r'''
emit(compact_demo(collect_packets(PARAMS, _read, now_utc()), now_utc()))
'''


def embedded_source() -> str:
    """review_packet's pure functions, then the page compaction, as they run inside the sandbox."""
    return rp.embedded_source() + embed("", EMBED_CONSTANTS, (gap_line, compact_demo))


@register("demo",
          "Compact page JSON for the public demo: three names, coverage, headline ratios with dates, gaps and receipts.",
          {"slugs": "list", "packet_url": "str"})
def demo(slugs=DEFAULT_SLUGS, packet_url=None) -> SandboxJob:
    params = rp.packet_params(slugs, packet_url)
    return SandboxJob(
        name="demo",
        body=embedded_source() + DRIVER,
        params=params,
        hosts=(LIQUILENS_HOST,),
        timeout=180,
        description=REGISTRY["demo"].description,
    )
