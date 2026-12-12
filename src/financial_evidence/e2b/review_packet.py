"""Upgrade 4: evidence-only institution review packets (job ``review_packet``).

For each slug the job reads the LiquiLens institution record, the monitoring
watchlist and the Failure Radar board, plus the upstream review packet when the
owner supplies its route, and assembles a handoff packet for a human reviewer:
identity, period, metrics with their source and as-of dates, gaps listed one
by one, supervisory or enforcement notes when a read carries them, receipts
for every read, and a fixed disclaimer. It never scores, ranks or fills a gap.

LiquiLens serves its own review packet only for names with a fresh vetted
Failure Radar dossier. A name outside that set comes back ``not_covered``; the
packet says so and is still built from the other reads.

The functions above ``# -- job wiring`` are pure and stdlib-only. They are
copied verbatim into the sandbox program by ``_embed.embed`` and can be
called directly in offline tests.
"""

from __future__ import annotations

import json
import math
import re
from urllib.parse import urlencode, urlsplit

from ._embed import embed
from .jobs import LIQUILENS_HOST, LIQUILENS_INSTITUTIONS, REGISTRY, clean_slugs, register
from .runner import SandboxJob

SCHEMA = "financial-evidence.review-packet.v1"
RESULT_SCHEMA = "financial-evidence.review-packets.v1"
DISCLAIMER = (
    "Human-review handoff of cited public evidence. It is not a score, a rating, a credit opinion, "
    "a supervisory finding, a deposit-safety attestation or investment advice. Every figure keeps its "
    "source and as-of date; missing evidence is listed as a gap and is never filled."
)
NOT_COVERED_NOTE = (
    "LiquiLens serves review packets only for names with a fresh vetted Failure Radar dossier. "
    "This packet is built from the institution record, the monitor and the board instead."
)
CORE_METRICS = ("gnpa_pct", "nnpa_pct", "crar_pct")
METRIC_ORDER = ("gnpa_pct", "nnpa_pct", "pcr_pct", "crar_pct", "cet1_pct", "tier1_pct", "casa_pct", "lcr_pct")
METRIC_LABELS = {
    "gnpa_pct": "Gross NPA ratio",
    "nnpa_pct": "Net NPA ratio",
    "pcr_pct": "Provision coverage ratio",
    "crar_pct": "Capital adequacy ratio (CRAR)",
    "cet1_pct": "CET1 ratio",
    "tier1_pct": "Tier 1 ratio",
    "casa_pct": "CASA ratio",
    "lcr_pct": "Liquidity coverage ratio",
}
SUPERVISORY_KEYS = (
    "enforcement", "enforcement_actions", "penalties", "supervisory", "supervisory_actions",
    "supervisory_notes", "regulatory_actions", "pca", "saf",
)
BLOCKING_RIGHTS = ("restricted", "derived_only", "denied")
BOARD_ROW_KEYS = ("rows", "institutions", "board", "items")
TEXT_LIMIT = 500
LIST_LIMIT = 20
GAP_LIMIT = 60


def clip_text(value, limit=TEXT_LIMIT):
    """Upstream text is data: collapse it to one line and bound its length."""
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def clip_value(value, depth=0):
    """Bounded copy of upstream JSON: strings clipped, lists and objects capped."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return clip_text(value)
    if depth >= 3:
        return clip_text(json.dumps(value, sort_keys=True, default=str))
    if isinstance(value, (list, tuple)):
        return [clip_value(item, depth + 1) for item in list(value)[:LIST_LIMIT]]
    if isinstance(value, dict):
        return {str(key)[:80]: clip_value(item, depth + 1) for key, item in list(value.items())[:LIST_LIMIT]}
    return clip_text(value)


def first_https(values):
    """First https URL in a string, a list of strings or a list of {"url": ...} objects."""
    if isinstance(values, (str, dict)):
        values = [values]
    if not isinstance(values, (list, tuple)):
        return None
    for value in values:
        if isinstance(value, dict):
            value = value.get("url")
        if isinstance(value, str) and value.startswith("https://") and " " not in value:
            return value[:500]
    return None


def make_gap(area, field, status, reason, origin, action=None):
    gap = {"area": clip_text(area, 80), "field": clip_text(field, 120), "status": clip_text(status, 80),
           "reason": clip_text(reason), "origin": origin}
    if action:
        gap["review_step"] = clip_text(action)
    return gap


def finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def ordered_metric_names(metrics):
    names = [name for name in METRIC_ORDER if name in metrics]
    return names + sorted(str(name) for name in metrics if name not in METRIC_ORDER)


def record_blocked(record):
    rights = str(record.get("rights_status") or "").strip().lower()
    return rights in BLOCKING_RIGHTS or record.get("publication_allowed") is False


def metric_rows(record, gaps):
    """One row per metric in the record; values only where the record marks them observed."""
    metrics = record.get("metrics") if isinstance(record.get("metrics"), dict) else {}
    record_source = first_https(record.get("sources")) or first_https(record.get("source_url"))
    record_period = record.get("period_end")
    blocked = record_blocked(record)
    rows = []
    for name in ordered_metric_names(metrics):
        item = metrics.get(name) if isinstance(metrics.get(name), dict) else {}
        status = clip_text(item.get("status"), 80) or "not_reported"
        number = finite_number(item.get("value"))
        observed = status == "observed" and number is not None and not blocked
        as_of, as_of_basis = item.get("as_of") or item.get("period_end"), "metric"
        if not as_of:
            as_of, as_of_basis = record_period, "record_period_end"
        if not as_of:
            as_of_basis = None
        source = first_https(item.get("source_url")) or first_https(item.get("sources")) or first_https(item.get("source"))
        source_basis = "metric" if source else None
        if not source and record_source:
            source, source_basis = record_source, "record_sources"
        rows.append({
            "metric": name,
            "label": METRIC_LABELS.get(name, name),
            "value": number if observed else None,
            "unit": clip_text(item.get("unit"), 40),
            "status": status,
            "basis": clip_text(item.get("basis"), 200),
            "as_of": clip_text(as_of, 40),
            "as_of_basis": as_of_basis,
            "source": source,
            "source_basis": source_basis,
        })
        if not observed:
            if status == "observed" and blocked:
                reason = "The record's rights status does not allow republishing this value."
            elif status == "observed":
                reason = "The record marks this metric observed but gives no finite number."
            else:
                reason = f"Metric status is {status}; no value is shown."
            gaps.append(make_gap("metric", name, status, reason, "institution_record"))
            continue
        if not as_of:
            gaps.append(make_gap("metric", name, "no_as_of", "The record gives no as-of date for this figure.",
                                 "institution_record"))
        if not source:
            gaps.append(make_gap("metric", name, "no_source", "The record gives no source URL for this figure.",
                                 "institution_record"))
    for name in CORE_METRICS:
        if name not in metrics:
            gaps.append(make_gap("metric", name, "absent_from_record",
                                 "This core ratio is not in the institution record.", "institution_record"))
    if blocked:
        gaps.append(make_gap("rights", "rights_status", clip_text(record.get("rights_status"), 80) or "not_publishable",
                             "The record restricts republishing; values are withheld.", "institution_record"))
    return rows


def monitor_row_for(monitor, slug):
    """(row, status) for one slug in a monitoring watchlist document."""
    if not isinstance(monitor, dict):
        return None, "unavailable"
    not_covered = monitor.get("not_covered")
    if isinstance(not_covered, list) and slug in [str(item).lower() for item in not_covered]:
        return None, "not_covered"
    rows = monitor.get("rows")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and str(row.get("slug") or "").lower() == slug:
                return row, "tracked"
    return None, "not_listed"


def board_listing(board, slug):
    """Whether a slug is on the Failure Radar board. ``listed`` is None when the board shape is unknown."""
    if not isinstance(board, dict):
        return {"listed": None, "as_of": None, "basis": None, "reason": "board not read"}
    for key in BOARD_ROW_KEYS:
        rows = board.get(key)
        if isinstance(rows, list) and any(isinstance(row, dict) and row.get("slug") for row in rows):
            slugs = {str(row.get("slug")).lower() for row in rows if isinstance(row, dict) and row.get("slug")}
            return {"listed": slug in slugs, "as_of": clip_text(board.get("as_of"), 40), "basis": "board." + key,
                    "board_rows": len(rows)}
    return {"listed": None, "as_of": clip_text(board.get("as_of"), 40), "basis": None,
            "reason": "board shape not recognised; no slug list found"}


def packet_status(document):
    """Normalised status of an upstream review packet document."""
    if not isinstance(document, dict):
        return None
    status = document.get("status")
    if not status and isinstance(document.get("packet"), dict):
        status = document["packet"].get("status")
    status = str(status or "").strip().lower()
    return status or None


def review_coverage(packet_requested, packet, packet_error, board_info):
    """Coverage of the upstream review packet, from the packet itself or, failing that, the board."""
    status = packet_status(packet)
    if packet_requested and status in ("covered", "not_covered"):
        note = NOT_COVERED_NOTE if status == "not_covered" else None
        if packet_error:
            note = (note + " " if note else "") + f"Read returned {packet_error}."
        return {"status": status, "basis": "review_packet", "note": note}
    if packet_requested and packet_error:
        return {"status": "unavailable", "basis": "review_packet", "note": f"Review packet read failed ({packet_error})."}
    if packet_requested:
        return {"status": status or "unrecognised", "basis": "review_packet",
                "note": "The review packet did not report covered or not_covered."}
    if board_info.get("listed") is False:
        return {"status": "not_covered", "basis": "failure_radar_board",
                "note": "Not on the Failure Radar board. " + NOT_COVERED_NOTE}
    if board_info.get("listed") is True:
        return {"status": "unknown", "basis": "failure_radar_board",
                "note": "On the Failure Radar board; the review packet route was not read, so dossier freshness is not confirmed."}
    return {"status": "unknown", "basis": "none", "note": "Neither the review packet nor the board could be read."}


def supervisory_notes(sources):
    """Notes under known enforcement or supervisory keys, copied as bounded data with their origin."""
    notes = []
    for origin, document in sources:
        if not isinstance(document, dict):
            continue
        for key in SUPERVISORY_KEYS:
            value = document.get(key)
            if value in (None, "", [], {}):
                continue
            notes.append({"key": key, "origin": origin, "value": clip_value(value)})
    return notes


def clean_receipts(receipts):
    seen, cleaned = set(), []
    for receipt in receipts:
        if not isinstance(receipt, dict) or not receipt.get("url"):
            continue
        key = (receipt.get("url"), receipt.get("sha256"))
        if key in seen:
            continue
        seen.add(key)
        item = {"url": receipt.get("url"), "sha256": receipt.get("sha256"), "retrieved_utc": receipt.get("retrieved_utc")}
        if receipt.get("bytes") is not None:
            item["bytes"] = receipt.get("bytes")
        if receipt.get("http_status") is not None:
            item["http_status"] = receipt.get("http_status")
        cleaned.append(item)
    return cleaned


def assemble_packet(slug, generated_utc, record=None, record_error=None, monitor=None, monitor_error=None,
                    monitor_requested=True, board=None, board_error=None, packet=None, packet_error=None,
                    packet_requested=False, receipts=()):
    """Build one evidence-only handoff packet. Every input may be missing; each absence becomes a gap."""
    gaps = []
    record = record if isinstance(record, dict) and not record_error else None
    if record is None:
        gaps.append(make_gap("institution_record", None, "unavailable",
                             f"The institution record could not be read ({record_error or 'no record'}).",
                             "institution_record"))
    row, monitor_status = monitor_row_for(monitor, slug)
    if not monitor_requested:
        monitor_status = "not_requested"
    elif monitor_error and row is None:
        monitor_status = "unavailable"
    board_info = board_listing(board if not board_error else None, slug)
    if board_error:
        board_info["reason"] = f"board read failed ({board_error})"
    coverage = review_coverage(packet_requested, packet, packet_error, board_info)

    metrics = metric_rows(record, gaps) if record is not None else []
    if coverage["status"] == "not_covered":
        gaps.append(make_gap("review_packet", None, "not_covered", coverage["note"], coverage["basis"]))
    elif coverage["status"] in ("unavailable", "unknown", "unrecognised"):
        gaps.append(make_gap("review_packet", None, coverage["status"], coverage["note"], coverage["basis"]))
    if monitor_status in ("not_covered", "not_listed", "unavailable"):
        reason = {"not_covered": "The monitor lists this slug as not covered.",
                  "not_listed": "The monitor returned no row for this slug.",
                  "unavailable": f"The monitor could not be read ({monitor_error or 'no document'})."}[monitor_status]
        gaps.append(make_gap("monitor", None, monitor_status, reason, "monitor"))
    if row is not None:
        for item in (row.get("gaps") or [])[:GAP_LIMIT]:
            if isinstance(item, dict):
                gaps.append(make_gap(item.get("category") or "monitor", item.get("field"), item.get("status"),
                                     item.get("reason"), "monitor", item.get("action")))

    notes = supervisory_notes([("institution_record", record), ("review_packet", packet if packet_requested else None)])
    if not notes:
        gaps.append(make_gap("supervisory", None, "not_in_reads",
                             "No enforcement or supervisory notes appear in these reads. Absence here is not "
                             "evidence that none exist; check the RBI supervisory record separately.", "packet"))

    record = record or {}
    row = row or {}
    name = record.get("name") or row.get("name")
    return {
        "schema": SCHEMA,
        "slug": slug,
        "generated_utc": generated_utc,
        "identity": {
            "slug": slug,
            "name": clip_text(name, 200),
            "name_source": "institution_record" if record.get("name") else ("monitor" if row.get("name") else None),
            "institution_type": clip_text(record.get("institution_type") or row.get("institution_type"), 80),
            "sector": clip_text(record.get("sector"), 80),
        },
        "period": {
            "period_end": clip_text(record.get("period_end"), 40),
            "publication_date": clip_text(record.get("publication_date"), 40),
            "available_at": clip_text(record.get("available_at"), 40),
            "monitor_latest_period": clip_text(row.get("latest_period"), 40),
            "monitor_as_of": clip_text(monitor.get("as_of"), 40) if isinstance(monitor, dict) else None,
        },
        "coverage": {
            "review_packet": coverage,
            "failure_radar_board": board_info,
            "monitor": {"status": monitor_status, "row_status": clip_text(row.get("status"), 80),
                        "coverage_complete": row.get("coverage_complete") if isinstance(row.get("coverage_complete"), bool) else None},
            "institution_record": "read" if record else "unavailable",
        },
        "metrics": metrics,
        "gaps": gaps,
        "supervisory_notes": notes,
        "monitor_warnings": [clip_value(item) for item in (row.get("warnings") or [])[:LIST_LIMIT]],
        "receipts": clean_receipts(receipts),
        "disclaimer": DISCLAIMER,
    }


def collect_packets(params, read, generated_utc):
    """Run every read through ``read(url) -> (document, receipt, error)`` and assemble one packet per slug."""
    slugs = list(params["slugs"])
    board = board_receipt = board_error = None
    if params.get("board_url"):
        board, board_receipt, board_error = read(params["board_url"])
    monitor_reads = {}
    if params.get("monitor_url"):
        size = max(1, int(params.get("monitor_batch") or 5))
        for start in range(0, len(slugs), size):
            batch = slugs[start:start + size]
            outcome = read(params["monitor_url"] + "?" + urlencode({"slugs": ",".join(batch)}))
            for slug in batch:
                monitor_reads[slug] = outcome
    packets = []
    for slug in slugs:
        record, record_receipt, record_error = read(params["record_base"] + "/" + slug)
        packet = packet_receipt = packet_error = None
        if params.get("packet_url"):
            packet, packet_receipt, packet_error = read(params["packet_url"].replace("{slug}", slug))
        monitor, monitor_receipt, monitor_error = monitor_reads.get(slug, (None, None, None))
        packets.append(assemble_packet(
            slug, generated_utc, record=record, record_error=record_error,
            monitor=monitor, monitor_error=monitor_error, monitor_requested=bool(params.get("monitor_url")),
            board=board, board_error=board_error, packet=packet, packet_error=packet_error,
            packet_requested=bool(params.get("packet_url")),
            receipts=[item for item in (record_receipt, packet_receipt, monitor_receipt, board_receipt) if item]))
    return packets


def md_text(value, limit=TEXT_LIMIT):
    """Plain text for Markdown: one line, table pipes and raw HTML neutralised."""
    if value is None or value == "":
        return "not reported"
    text = clip_text(value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str), limit)
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;").replace("`", "'")


def md_table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(md_text(cell, 200) for cell in row) + " |")
    return lines


def render_markdown(packets):
    """Markdown for one packet or a list of packets, in the order given."""
    if isinstance(packets, dict):
        packets = [packets]
    out = []
    for index, packet in enumerate(packets):
        if index:
            out += ["", "---", ""]
        identity, period, coverage = packet["identity"], packet["period"], packet["coverage"]
        out += [f"# Review packet: {md_text(identity.get('name') or packet['slug'], 200)} ({md_text(packet['slug'], 100)})", "",
                "> " + DISCLAIMER, "", f"Generated (UTC): {md_text(packet.get('generated_utc'))}", "", "## Identity", ""]
        out += md_table(["Field", "Value"], [["Slug", identity.get("slug")], ["Name", identity.get("name")],
                                             ["Name source", identity.get("name_source")],
                                             ["Institution type", identity.get("institution_type")],
                                             ["Sector", identity.get("sector")]])
        out += ["", "## Period", ""]
        out += md_table(["Field", "Value"], [["Period end", period.get("period_end")],
                                             ["Publication date", period.get("publication_date")],
                                             ["Available at", period.get("available_at")],
                                             ["Monitor latest period", period.get("monitor_latest_period")],
                                             ["Monitor as of", period.get("monitor_as_of")]])
        review, board, monitor = coverage["review_packet"], coverage["failure_radar_board"], coverage["monitor"]
        listed = {True: "listed", False: "not listed", None: "unknown"}[board.get("listed")]
        out += ["", "## Coverage", "",
                f"- LiquiLens review packet: **{md_text(review.get('status'))}** (basis: {md_text(review.get('basis'))})."
                + (f" {md_text(review.get('note'))}" if review.get("note") else ""),
                f"- Failure Radar board: {listed} (board as of {md_text(board.get('as_of'))}).",
                f"- Institution monitor: {md_text(monitor.get('status'))}.",
                f"- Institution record: {md_text(coverage.get('institution_record'))}."]
        out += ["", "## Metrics", ""]
        if packet["metrics"]:
            out += md_table(["Metric", "Value", "Unit", "Status", "As of", "Source"],
                            [[m.get("label"), m.get("value"), m.get("unit"), m.get("status"), m.get("as_of"), m.get("source")]
                             for m in packet["metrics"]])
        else:
            out.append("No metrics in these reads.")
        out += ["", "## Gaps", ""]
        if packet["gaps"]:
            for number, gap in enumerate(packet["gaps"], 1):
                where = md_text(gap.get("area")) + (f" / {md_text(gap.get('field'))}" if gap.get("field") else "")
                line = f"{number}. **{where}**: {md_text(gap.get('status'))}. {md_text(gap.get('reason'))} (from {md_text(gap.get('origin'))})"
                if gap.get("review_step"):
                    line += f" Review step: {md_text(gap.get('review_step'))}"
                out.append(line)
        else:
            out.append("No gaps recorded in these reads.")
        out += ["", "## Supervisory and enforcement notes", ""]
        if packet["supervisory_notes"]:
            for note in packet["supervisory_notes"]:
                out.append(f"- {md_text(note.get('key'))} (from {md_text(note.get('origin'))}): {md_text(note.get('value'))}")
        else:
            out.append("None in these reads; see the gaps above.")
        out += ["", "## Receipts", ""]
        if packet["receipts"]:
            out += md_table(["URL", "SHA-256", "Retrieved (UTC)"],
                            [[r.get("url"), r.get("sha256"), r.get("retrieved_utc")] for r in packet["receipts"]])
        else:
            out.append("No reads completed.")
    return "\n".join(out).rstrip() + "\n"


def packet_result(packets):
    """The job's result: packets, their Markdown, and a count of review-packet coverage states."""
    counts = {}
    for packet in packets:
        status = packet["coverage"]["review_packet"]["status"]
        counts[status] = counts.get(status, 0) + 1
    return {"schema": RESULT_SCHEMA, "packets": packets, "markdown": render_markdown(packets),
            "review_packet_status_counts": counts, "disclaimer": DISCLAIMER}


# -- job wiring (runs on the caller's machine, not embedded) -----------------

# Same route as workflows.MONITOR; repeated here so importing this module stays light.
MONITOR_WATCHLIST = f"https://{LIQUILENS_HOST}/api/experimental/v1/banking/monitoring/watchlist"
FAILURE_RADAR_BOARD = f"https://{LIQUILENS_HOST}/api/failure-radar/board"
MONITOR_BATCH = 5
MAX_SLUGS = 10
PACKET_URL = re.compile(r"^https://api\.liquilens\.in/[A-Za-z0-9/_.\-]*\{slug\}[A-Za-z0-9/_.\-]*(\?[A-Za-z0-9_.\-=&]*)?$")

EMBED_IMPORTS = """
import json
import math
from urllib.parse import urlencode
"""
EMBED_CONSTANTS = {
    "SCHEMA": SCHEMA, "RESULT_SCHEMA": RESULT_SCHEMA, "DISCLAIMER": DISCLAIMER, "NOT_COVERED_NOTE": NOT_COVERED_NOTE,
    "CORE_METRICS": CORE_METRICS, "METRIC_ORDER": METRIC_ORDER, "METRIC_LABELS": METRIC_LABELS,
    "SUPERVISORY_KEYS": SUPERVISORY_KEYS, "BLOCKING_RIGHTS": BLOCKING_RIGHTS, "BOARD_ROW_KEYS": BOARD_ROW_KEYS,
    "TEXT_LIMIT": TEXT_LIMIT, "LIST_LIMIT": LIST_LIMIT, "GAP_LIMIT": GAP_LIMIT,
}
EMBED_FUNCTIONS = (
    clip_text, clip_value, first_https, make_gap, finite_number, ordered_metric_names, record_blocked,
    metric_rows, monitor_row_for, board_listing, packet_status, review_coverage, supervisory_notes,
    clean_receipts, assemble_packet, collect_packets, md_text, md_table, render_markdown, packet_result,
)

# Reads through the PRELUDE's fetch(), so every read is host-checked and gets a receipt.
# An HTTP error with a JSON body keeps that body and a receipt, because an
# upstream "not_covered" may arrive with a non-200 status.
READ_HELPER = r'''
def _read(url):
    try:
        data, receipt = fetch_json(url)
        return data, receipt, None
    except Exception as exc:  # the gap stays visible, never filled
        code = getattr(exc, "code", None)
        error = type(exc).__name__ + (f" {code}" if isinstance(code, int) else "")
        if isinstance(code, int) and hasattr(exc, "read"):
            try:
                raw = exc.read(1_000_000)
                receipt = {"url": url, "sha256": _hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
                           "retrieved_utc": now_utc(), "http_status": code}
                return _json.loads(raw.decode("utf-8")), receipt, error
            except Exception:
                pass
        return None, None, error
'''

DRIVER = READ_HELPER + r'''
emit(packet_result(collect_packets(PARAMS, _read, now_utc())))
'''


def embedded_source() -> str:
    """The pure functions as they run inside the sandbox."""
    return embed(EMBED_IMPORTS, EMBED_CONSTANTS, EMBED_FUNCTIONS)


def clean_packet_url(value: str | None) -> str | None:
    """The owner-supplied route of the upstream review packet, with ``{slug}`` where the slug goes."""
    if value in (None, ""):
        return None
    value = str(value).strip()
    if value.count("{slug}") != 1 or not PACKET_URL.match(value):
        raise ValueError("packet_url must be https://api.liquilens.in/... with {slug} exactly once and no other braces")
    parts = urlsplit(value.replace("{slug}", "x"))
    if parts.fragment or parts.username or parts.port:
        raise ValueError("packet_url takes no fragment, credentials or port")
    return value


def packet_params(slugs, packet_url=None, include_monitor=True, include_board=True) -> dict:
    return {
        "slugs": clean_slugs(slugs, limit=MAX_SLUGS),
        "record_base": LIQUILENS_INSTITUTIONS,
        "monitor_url": MONITOR_WATCHLIST if include_monitor else None,
        "monitor_batch": MONITOR_BATCH,
        "board_url": FAILURE_RADAR_BOARD if include_board else None,
        "packet_url": clean_packet_url(packet_url),
    }


@register("review_packet",
          "Evidence-only human-review packet per institution: identity, period, sourced metrics, gaps, "
          "supervisory notes and receipts. Not a score.",
          {"slugs": "list", "packet_url": "str", "include_monitor": "bool", "include_board": "bool"})
def review_packet(slugs, packet_url=None, include_monitor=True, include_board=True) -> SandboxJob:
    return SandboxJob(
        name="review_packet",
        body=embedded_source() + DRIVER,
        params=packet_params(slugs, packet_url, include_monitor, include_board),
        hosts=(LIQUILENS_HOST,),
        timeout=240,
        description=REGISTRY["review_packet"].description,
    )


def markdown_from_envelope(envelope: dict) -> str:
    """Markdown for a saved ``review_packet`` run envelope (``run ... --out run.json``)."""
    result = envelope.get("result", envelope)
    if result.get("schema") != RESULT_SCHEMA:
        raise ValueError("not a review_packet result")
    return render_markdown(result["packets"])
