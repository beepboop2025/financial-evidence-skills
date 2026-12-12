"""Upgrade 6: audit NAFSCOB co-operative census records (job ``census``).

Takes census records for one state (Rajasthan by default), either inline or
from one https URL, and flags what needs a refresh: stale as-of dates, zero
loans beside non-zero deposits, a missing geography link, duplicate or
missing ids, and missing dates, states or amounts. The output is a worklist
sorted by severity. It audits record hygiene only: it does not score,
rate or rank the co-operatives.

The functions above ``# -- job wiring`` are pure and stdlib-only; they are
copied into the sandbox program and are called directly in offline tests.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import math
import re
from datetime import date
from urllib.parse import urlsplit

from ._embed import embed
from .jobs import REGISTRY, register
from .runner import HOST, SandboxJob

CENSUS_SCHEMA = "financial-evidence.coop-census-audit.v1"
DEFAULT_STATE = "Rajasthan"
DEFAULT_MAX_AGE_DAYS = 540
SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}
SEVERITY_WEIGHT = {"high": 3, "medium": 2, "low": 1}
FLAG_SEVERITY = {
    "duplicate_id": "high",
    "missing_id": "high",
    "zero_loans_with_deposits": "high",
    "stale": "medium",
    "missing_as_of": "medium",
    "missing_geography_link": "medium",
    "missing_state": "low",
    "missing_amounts": "low",
}
FLAG_ACTIONS = {
    "duplicate_id": "Decide which row is the census record of record, then retire or re-key the others.",
    "missing_id": "Attach the NAFSCOB census id before any other refresh step.",
    "zero_loans_with_deposits": "Re-read loans outstanding in the NAFSCOB source; zero loans beside non-zero deposits is unusual for a lending co-operative and is often an entry gap.",
    "stale": "Refresh the figures from the latest NAFSCOB release and record its as-of date.",
    "missing_as_of": "Record the reporting date or financial year from the source.",
    "missing_geography_link": "Link the record to its districts so the co-op lending districts read can serve it.",
    "missing_state": "Record the state from the source.",
    "missing_amounts": "Record loans and deposits from the source, or mark them not disclosed.",
}
ID_KEYS = ("id", "census_id", "nafscob_id")
NAME_KEYS = ("name", "institution_name", "bank_name")
STATE_KEYS = ("state", "state_name")
AS_OF_KEYS = ("as_of", "reference_date", "period_end", "financial_year")
LOAN_KEYS = ("loans_outstanding", "loans", "advances", "loans_and_advances")
DEPOSIT_KEYS = ("deposits", "total_deposits")
GEO_KEYS = ("geography_link", "geography_link_status", "geography")
GEO_LIST_KEYS = ("district_ids", "districts")
GEO_MISSING = ("", "missing", "none", "null", "unlinked", "not_linked", "unmatched", "unavailable", "pending", "unknown")
RECORD_LIST_KEYS = ("records", "rows", "results", "items", "institutions")
LIMITATIONS = (
    "Record-hygiene audit of NAFSCOB-reported census rows, not a regulator filing, a score or a rating. "
    "A flag says what to re-check in the source; it does not say a co-operative is weak or strong. "
    "Financial-year as-of values are read as 31 March of the closing year."
)


def pick(record, keys):
    for key in keys:
        if key in record and record[key] is not None:
            return key, record[key]
    return None, None


def norm_text(value):
    return " ".join(str(value).split()).lower() if value is not None else ""


def parse_as_of(value):
    """(ISO date or None, basis). A financial year such as 2023-24 ends on 31 March of the closing year."""
    if value is None or value == "":
        return None, "missing"
    text = str(value).strip()
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?", text)
    if match:
        try:
            return date(int(match[1]), int(match[2]), int(match[3])).isoformat(), "date"
        except ValueError:
            return None, "unparseable"
    match = re.fullmatch(r"(?:FY\s*)?(\d{4})\s*[-/]\s*(\d{2}|\d{4})", text, re.IGNORECASE)
    if match:
        start, end = int(match[1]), match[2]
        closing = int(end) if len(end) == 4 else (start // 100) * 100 + int(end)
        if closing == start + 1:
            return date(closing, 3, 31).isoformat(), "financial_year_end"
        if len(end) == 2 and 1 <= int(end) <= 12 and not text.upper().startswith("FY"):
            year, month = start, int(end)
            return date(year, month, calendar.monthrange(year, month)[1]).isoformat(), "month_end"
        return None, "unparseable"
    if re.fullmatch(r"\d{4}", text):
        return None, "year_only_ambiguous"
    return None, "unparseable"


def parse_amount(value):
    """(number or None, status) for a loans or deposits figure."""
    if value is None or value == "":
        return None, "missing"
    if isinstance(value, bool):
        return None, "unreadable"
    if isinstance(value, (int, float)):
        return (value, "ok") if math.isfinite(value) else (None, "unreadable")
    text = str(value).replace(",", "").replace(" ", "")
    try:
        number = float(text)
    except ValueError:
        return None, "unreadable"
    return (number, "ok") if math.isfinite(number) else (None, "unreadable")


def geography_status(record):
    """(linked, raw status) for a record's geography link."""
    _, value = pick(record, GEO_KEYS)
    districts = None
    if isinstance(value, dict):
        districts = value.get("district_ids") or value.get("districts")
        value = value.get("status")
    if isinstance(value, list):
        districts, value = value, None
    if value is not None:
        raw = " ".join(str(value).split())
        return norm_text(raw).replace(" ", "_") not in GEO_MISSING, raw[:80]
    if districts is None:
        _, districts = pick(record, GEO_LIST_KEYS)
    if isinstance(districts, list) and any(str(item).strip() for item in districts):
        return True, f"{len(districts)} districts"
    return False, None


def normalise_record(raw, row):
    record = raw if isinstance(raw, dict) else {}
    _, record_id = pick(record, ID_KEYS)
    _, name = pick(record, NAME_KEYS)
    _, state = pick(record, STATE_KEYS)
    _, as_of_raw = pick(record, AS_OF_KEYS)
    as_of, as_of_basis = parse_as_of(as_of_raw)
    loans, loans_status = parse_amount(pick(record, LOAN_KEYS)[1])
    deposits, deposits_status = parse_amount(pick(record, DEPOSIT_KEYS)[1])
    linked, geo_raw = geography_status(record)
    record_id = " ".join(str(record_id).split())[:120] if record_id not in (None, "") else None
    return {
        "row": row, "id": record_id, "name": " ".join(str(name).split())[:200] if name else None,
        "state": " ".join(str(state).split())[:80] if state else None,
        "as_of": as_of, "as_of_basis": as_of_basis, "as_of_raw": str(as_of_raw)[:40] if as_of_raw is not None else None,
        "loans": loans, "loans_status": loans_status, "deposits": deposits, "deposits_status": deposits_status,
        "geography_linked": linked, "geography_link": geo_raw, "is_object": isinstance(raw, dict),
    }


def extract_records(document):
    """The list of census rows in a fetched document or an inline value."""
    if isinstance(document, list):
        return document
    if isinstance(document, dict):
        for key in RECORD_LIST_KEYS:
            if isinstance(document.get(key), list):
                return document[key]
    raise ValueError("no list of census records found (expected a list or one of: " + ", ".join(RECORD_LIST_KEYS) + ")")


def flag(name, detail):
    return {"flag": name, "severity": FLAG_SEVERITY[name], "detail": detail}


def record_flags(item, duplicates, reference, max_age_days):
    flags = []
    if not item["id"]:
        flags.append(flag("missing_id", "No census id in the row." if item["is_object"] else "The row is not an object."))
    elif duplicates.get(item["id"].lower(), 1) > 1:
        flags.append(flag("duplicate_id", f"The id appears {duplicates[item['id'].lower()]} times in scope."))
    if item["as_of"] is None:
        flags.append(flag("missing_as_of", f"As-of value is {item['as_of_basis'].replace('_', ' ')}"
                          + (f" ({item['as_of_raw']})." if item["as_of_raw"] else ".")))
    else:
        age = (reference - date.fromisoformat(item["as_of"])).days
        if age > max_age_days:
            entry = flag("stale", f"As of {item['as_of']}, {age} days before {reference.isoformat()} (limit {max_age_days}).")
            if age > 2 * max_age_days:
                entry["severity"] = "high"
            flags.append(entry)
    if item["loans_status"] == "ok" and item["deposits_status"] == "ok" and item["loans"] == 0 and item["deposits"] > 0:
        flags.append(flag("zero_loans_with_deposits", f"Loans are 0 while deposits are {item['deposits']}."))
    elif item["loans_status"] != "ok" or item["deposits_status"] != "ok":
        flags.append(flag("missing_amounts", f"Loans {item['loans_status']}, deposits {item['deposits_status']}; "
                          "the zero-loan check could not run."))
    if not item["geography_linked"]:
        flags.append(flag("missing_geography_link",
                          f"Geography link is {item['geography_link']}." if item["geography_link"] else "No geography link in the row."))
    if not item["state"]:
        flags.append(flag("missing_state", "No state in the row; kept in scope."))
    return flags


def worklist_key(entry):
    worst = min(SEVERITY_RANK[item["severity"]] for item in entry["flags"])
    weight = sum(SEVERITY_WEIGHT[item["severity"]] for item in entry["flags"])
    age = entry["age_days"] if entry["age_days"] is not None else -1
    return (worst, -weight, -age, (entry["id"] or "").lower(), entry["row"])


def audit_census(records, state=DEFAULT_STATE, max_age_days=DEFAULT_MAX_AGE_DAYS, reference_date=None):
    """Flag census rows for refresh and return them as a worklist, most severe first."""
    if reference_date is None:
        raise ValueError("reference_date is required (YYYY-MM-DD)")
    reference = date.fromisoformat(str(reference_date)[:10])
    target = norm_text(state)
    items = [normalise_record(raw, row) for row, raw in enumerate(records)]
    in_scope = [item for item in items if not item["state"] or norm_text(item["state"]) == target]
    out_of_scope = [item for item in items if item["state"] and norm_text(item["state"]) != target]
    duplicates = {}
    for item in in_scope:
        if item["id"]:
            duplicates[item["id"].lower()] = duplicates.get(item["id"].lower(), 0) + 1
    worklist, by_flag, by_severity = [], {}, {"high": 0, "medium": 0, "low": 0}
    for item in in_scope:
        flags = record_flags(item, duplicates, reference, max_age_days)
        if not flags:
            continue
        for entry in flags:
            by_flag[entry["flag"]] = by_flag.get(entry["flag"], 0) + 1
        severity = min((entry["severity"] for entry in flags), key=SEVERITY_RANK.get)
        by_severity[severity] += 1
        age = (reference - date.fromisoformat(item["as_of"])).days if item["as_of"] else None
        actions = []
        for entry in flags:
            if FLAG_ACTIONS[entry["flag"]] not in actions:
                actions.append(FLAG_ACTIONS[entry["flag"]])
        worklist.append({
            "id": item["id"], "name": item["name"], "row": item["row"], "severity": severity, "flags": flags,
            "actions": actions, "as_of": item["as_of"], "as_of_basis": item["as_of_basis"], "age_days": age,
            "loans": item["loans"], "deposits": item["deposits"], "geography_link": item["geography_link"],
        })
    worklist.sort(key=worklist_key)
    for rank, entry in enumerate(worklist, 1):
        entry["rank"] = rank
    return {
        "schema": CENSUS_SCHEMA,
        "state": state,
        "reference_date": reference.isoformat(),
        "max_age_days": max_age_days,
        "summary": {
            "records": len(items), "in_scope": len(in_scope), "out_of_scope": len(out_of_scope),
            "flagged": len(worklist), "clean": len(in_scope) - len(worklist),
            "by_flag": dict(sorted(by_flag.items())), "by_severity": by_severity,
        },
        "worklist": worklist,
        "out_of_scope_ids": [item["id"] for item in out_of_scope[:50]],
        "severity_rules": FLAG_SEVERITY,
        "limitations": LIMITATIONS,
    }


def inline_receipt(records):
    """A SHA-256 over the canonical JSON of inline records, so a run can be tied to its input."""
    raw = json.dumps(records, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {"url": None, "kind": "inline", "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


# -- job wiring (runs on the caller's machine, not embedded) -----------------

MAX_INLINE_RECORDS = 2000
MAX_INLINE_BYTES = 1_500_000
STATE = re.compile(r"^[A-Za-z][A-Za-z &.-]{1,59}$")
URL_PATH = re.compile(r"^[A-Za-z0-9/_.~\-]*$")
URL_QUERY = re.compile(r"^[A-Za-z0-9_.~\-=&,%]*$")

EMBED_IMPORTS = """
import calendar
import hashlib
import json
import math
import re
from datetime import date
"""
EMBED_CONSTANTS = {
    "CENSUS_SCHEMA": CENSUS_SCHEMA, "DEFAULT_STATE": DEFAULT_STATE, "DEFAULT_MAX_AGE_DAYS": DEFAULT_MAX_AGE_DAYS,
    "SEVERITY_RANK": SEVERITY_RANK, "SEVERITY_WEIGHT": SEVERITY_WEIGHT, "FLAG_SEVERITY": FLAG_SEVERITY,
    "FLAG_ACTIONS": FLAG_ACTIONS, "ID_KEYS": ID_KEYS, "NAME_KEYS": NAME_KEYS, "STATE_KEYS": STATE_KEYS,
    "AS_OF_KEYS": AS_OF_KEYS, "LOAN_KEYS": LOAN_KEYS, "DEPOSIT_KEYS": DEPOSIT_KEYS, "GEO_KEYS": GEO_KEYS,
    "GEO_LIST_KEYS": GEO_LIST_KEYS, "GEO_MISSING": GEO_MISSING, "RECORD_LIST_KEYS": RECORD_LIST_KEYS,
    "LIMITATIONS": LIMITATIONS,
}
EMBED_FUNCTIONS = (pick, norm_text, parse_as_of, parse_amount, geography_status, normalise_record, extract_records,
                   flag, record_flags, worklist_key, audit_census, inline_receipt)

DRIVER = r'''
if PARAMS.get("records") is not None:
    _document, _receipts = PARAMS["records"], [inline_receipt(PARAMS["records"])]
else:
    _document, _receipt = fetch_json(PARAMS["records_url"])
    _receipts = [_receipt]
_result = audit_census(extract_records(_document), state=PARAMS["state"], max_age_days=PARAMS["max_age_days"],
                       reference_date=PARAMS.get("reference_date") or now_utc()[:10])
_result["receipts"] = _receipts
emit(_result)
'''


def embedded_source() -> str:
    return embed(EMBED_IMPORTS, EMBED_CONSTANTS, EMBED_FUNCTIONS)


def clean_records_url(value: str) -> tuple[str, str]:
    """(url, host) for a plain https records URL: no credentials, port or fragment."""
    url = str(value).strip()
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if (parts.scheme != "https" or not HOST.match(host) or parts.username or parts.password or parts.port
            or parts.fragment or not URL_PATH.match(parts.path) or not URL_QUERY.match(parts.query)
            or parts.netloc.lower() != host):
        raise ValueError("records_url must be a plain https URL (no credentials, port or fragment)")
    return url, host


def clean_inline_records(records) -> list:
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_INLINE_RECORDS:
        raise ValueError(f"records must be a list of 1 to {MAX_INLINE_RECORDS} census rows")
    if any(not isinstance(item, dict) for item in records):
        raise ValueError("each census record must be a JSON object")
    if len(json.dumps(records)) > MAX_INLINE_BYTES:
        raise ValueError("inline records are too large; pass records_url instead")
    return records


@register("census",
          "Audit NAFSCOB co-operative census rows for one state (default Rajasthan): stale, zero loans with "
          "deposits, missing geography link, duplicate ids. Returns a refresh worklist by severity.",
          {"records_url": "str", "records": "json", "state": "str", "max_age_days": "int", "reference_date": "str"})
def census(records_url=None, records=None, state=DEFAULT_STATE, max_age_days=DEFAULT_MAX_AGE_DAYS,
           reference_date=None) -> SandboxJob:
    if (records_url in (None, "")) == (records is None):
        raise ValueError("give exactly one of records_url or records")
    if not isinstance(state, str) or not STATE.match(state.strip()):
        raise ValueError("state must be a plain state name, for example Rajasthan")
    if isinstance(max_age_days, bool) or not isinstance(max_age_days, int) or not 1 <= max_age_days <= 3650:
        raise ValueError("max_age_days must be a whole number from 1 to 3650")
    if reference_date not in (None, ""):
        try:
            reference_date = date.fromisoformat(str(reference_date)).isoformat()
        except ValueError:
            raise ValueError("reference_date must be YYYY-MM-DD") from None
    else:
        reference_date = None
    params = {"state": state.strip(), "max_age_days": max_age_days, "reference_date": reference_date}
    hosts: tuple[str, ...] = ()
    if records is not None:
        params["records"] = clean_inline_records(records)
    else:
        params["records_url"], host = clean_records_url(records_url)
        hosts = (host,)
    return SandboxJob(
        name="census",
        body=embedded_source() + DRIVER,
        params=params,
        hosts=hosts,
        timeout=120,
        description=REGISTRY["census"].description,
    )

