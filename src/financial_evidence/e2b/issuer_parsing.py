"""Pull key ratios from the plain text of an issuer's results filing.

Debt-listed NBFCs disclose key ratios with their results under SEBI LODR
Regulation 52(4). This module reads the plain text of such a filing and keeps
only rows it can read without guessing: a known ratio label followed by one
value per column. Anything that names a ratio but cannot be read cleanly goes
to ``unparsed`` with a reason, so a reviewer sees it instead of a silent gap.

The module is self-contained (standard library only, no ``__future__``
import) because the sandbox job runs this exact source after the job prelude.
Parsed figures are unreviewed machine reads of a filing, not LiquiLens
evidence, until a reviewer checks them against the filing.
"""

import io
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser

PARSER_VERSION = "issuer-ratio-parser.v1"

METRICS = {
    "crar_pct": "Capital to risk-weighted assets ratio (CRAR)",
    "gnpa_pct": "Gross NPA ratio",
    "nnpa_pct": "Net NPA ratio",
    "gross_stage3_pct": "Gross Stage 3 assets ratio",
    "net_stage3_pct": "Net Stage 3 assets ratio",
    "lcr_pct": "Liquidity coverage ratio",
    "pcr_pct": "Provision coverage ratio",
}
SCOPES = ("standalone", "consolidated")

_MISSING = frozenset({"-", "--", "\u2013", "\u2014", "na", "n.a", "n.a.", "n/a", "nil", "nil."})
_FOOTNOTE = "*#^@\u2020\u2021"
_NUMBER = re.compile(
    r"^(?P<open>\()?(?P<sign>[-+])?"
    r"(?P<num>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
    r"(?P<pct1>%)?(?P<close>\))?(?P<suffix>%|x)?$",
    re.IGNORECASE,
)
_AMOUNT = re.compile(
    r"\u20b9|\brs\b\.?|\binr\b|\bcrores?\b|\bcr\b\.?|\blakhs?\b|\blacs?\b|\bmillions?\b|\bmn\b"
    r"|\bbillions?\b|\bbn\b|\bamount\b",
    re.IGNORECASE,
)
_TIMES = re.compile(r"\btimes\b|\(x\)", re.IGNORECASE)
_DECIMAL_OR_PCT = re.compile(r"\d+\.\d+|\d+\s?%")

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_COLUMN = re.compile(
    r"(?P<dmy>\b\d{1,2}[./-]\d{1,2}[./-]\d{4}\b)"
    r"|(?P<d_mon_y>\b\d{1,2}(?:st|nd|rd|th)?[\s-]+" + _MONTH + r"[\s,-]+\d{4}\b)"
    r"|(?P<mon_d_y>\b" + _MONTH + r"\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}\b)"
    r"|(?P<fq>\b(?:q[1-4]|h[12]|9m)\s*-?\s*fy\s*'?\d{2,4}(?:\s*-\s*\d{2,4})?\b)"
    r"|(?P<fy>\bfy\s*'?\d{2,4}(?:\s*-\s*\d{2,4})?\b)"
    r"|(?P<rel>\b(?:current|previous|corresponding|prior)\s+(?:period|quarter|year|half[\s-]year)\b)"
    r"|(?P<change>\b(?:change|variance|movement|y-?o-?y|q-?o-?q|bps)\b)",
    re.IGNORECASE,
)
_HEADER_FILLER = frozenset("""
particulars particular quarter quarters half year years ended ending as at on for the period periods
months month nine six three twelve audited unaudited reviewed refer note notes and of ratio ratios sr no
key financial information items item s ii iii iv to in figures standalone consolidated
""".split())


# ---------------------------------------------------------------- numbers

def parse_number(token):
    """Read one value cell. Returns a dict, or None when the token is not a value.

    Handles ``19.50%``, ``1,234.5``, ``(0.20)`` (negative), ``-0.2``, ``1.45x``
    and not-available markers such as ``-`` or ``NA`` (returned with
    ``missing`` true and no value).
    """
    raw = token
    token = token.strip().rstrip(_FOOTNOTE).replace("\u2212", "-")
    if token.lower() in _MISSING:
        return {"raw": raw, "missing": True, "value": None, "pct": False, "times": False}
    match = _NUMBER.match(token)
    if not match or bool(match.group("open")) != bool(match.group("close")):
        return None
    try:
        value = Decimal(match.group("num").replace(",", ""))
    except InvalidOperation:  # pragma: no cover - the pattern only admits digits
        return None
    if match.group("open") or match.group("sign") == "-":
        value = -value
    suffix = (match.group("suffix") or "").lower()
    return {"raw": raw, "missing": False, "value": value,
            "pct": bool(match.group("pct1")) or suffix == "%", "times": suffix == "x"}


def _split_values(line):
    """Split a line into (label, value cells) by reading value cells from the end."""
    tokens = line.split()
    cells = []
    index = len(tokens)
    pending_pct = False
    while index > 0:
        token = tokens[index - 1]
        if token == "%":
            if pending_pct:
                break
            pending_pct = True
            index -= 1
            continue
        cell = parse_number(token)
        if cell is None:
            break
        if pending_pct:
            cell["pct"] = True
            pending_pct = False
        cells.append(cell)
        index -= 1
    if pending_pct:
        index += 1
    cells.reverse()
    label = tokens[:index]
    # "Gross Stage 3 2.1 1.9" or "Tier 1 ...": the stage or tier number belongs to the label.
    if label and cells and label[-1].lower().strip("-") in ("stage", "tier") \
            and cells[0]["raw"].strip().upper() in ("1", "2", "3", "I", "II", "III"):
        label.append(cells.pop(0)["raw"])
    return " ".join(label), cells


# ---------------------------------------------------------------- labels

def _normalise_label(label):
    text = label.lower().replace("\u2013", "-").replace("\u2014", "-")
    text = re.sub(r"stage[\s-]*iii\b", "stage 3", text)
    text = re.sub(r"stage[\s-]*ii\b", "stage 2", text)
    text = re.sub(r"stage[\s-]*i\b", "stage 1", text)
    text = re.sub(r"stage[\s-]*(\d)\b", r"stage \1", text)
    text = re.sub(r"tier[\s-]*(?:i{1,2}|[12])\b", "tier", text)
    text = re.sub(r"non[\s-]*performing", "non performing", text)
    text = re.sub(r"risk[\s-]*weighted", "risk weighted", text)
    return re.sub(r"\s+", " ", text).strip()


def classify_label(label):
    """Return (metric ids, reason). Empty ids and no reason means not a tracked ratio."""
    text = _normalise_label(label)
    if re.search(r"\btier\b|\bcet ?1\b|common equity", text):
        return [], None  # a component of capital adequacy, not total CRAR
    if re.search(r"provision(?:ing)? coverage|\bpcr\b", text):
        return ["pcr_pct"], None
    if re.search(r"liquidity coverage|\blcr\b", text):
        return ["lcr_pct"], None
    found = []
    reasons = []
    if re.search(r"capital to risk|capital adequacy|\bcrar\b", text):
        found.append("crar_pct")
    gross = re.search(r"\bgross\b", text) is not None
    net = re.search(r"\bnet\b", text) is not None
    if re.search(r"stage 3|\bgs3\b|\bns3\b", text):
        is_gross = gross or re.search(r"\bgs3\b", text) is not None
        is_net = net or re.search(r"\bns3\b", text) is not None
        if is_gross:
            found.append("gross_stage3_pct")
        if is_net:
            found.append("net_stage3_pct")
        if not (is_gross or is_net):
            reasons.append("stage3_gross_or_net_unclear")
    if re.search(r"\bgnpa\b|\bnnpa\b|\bnpas?\b|non performing", text):
        is_gross = gross or re.search(r"\bgnpa\b", text) is not None
        is_net = net or re.search(r"\bnnpa\b", text) is not None
        if is_gross:
            found.append("gnpa_pct")
        if is_net:
            found.append("nnpa_pct")
        if not (is_gross or is_net):
            reasons.append("npa_gross_or_net_unclear")
    if len(found) > 1:
        return found, "multiple_metrics"
    if reasons:
        return found, reasons[0]
    return found, None


# ---------------------------------------------------------------- periods

def parse_period_end(label):
    """ISO date for a column label that states a calendar date, else None (no fiscal guessing).

    Numeric dates are read day first (30.09.2026), as Indian filings write them.
    """
    if not label:
        return None
    text = str(label).strip()
    try:
        if re.match(r"^\d{4}-\d{2}-\d{2}$", text):
            return date.fromisoformat(text).isoformat()
        return _parse_date(text)
    except ValueError:  # an impossible date such as 31.02.2026
        return None


def _parse_date(text):
    match = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$", text)
    if match:
        day, month, year = (int(part) for part in match.groups())
        return date(year, month, day).isoformat()
    lowered = text.lower().replace(",", " ")
    match = re.match(r"^(\d{1,2})(?:st|nd|rd|th)?[\s-]+([a-z]+)\.?[\s-]+(\d{4})$", lowered)
    if match:
        day, month, year = match.group(1), match.group(2), match.group(3)
    else:
        match = re.match(r"^([a-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?\s+(\d{4})$", lowered)
        if not match:
            return None
        month, day, year = match.group(1), match.group(2), match.group(3)
    number = _MONTHS.get(month[:3])
    if number is None:
        return None
    return date(int(year), number, int(day)).isoformat()


def _header_columns(line):
    """Column labels when the line is a table header of periods, else None."""
    matches = list(_COLUMN.finditer(line))
    if len(matches) < 2 or len(line) > 200:
        return None
    rest = _COLUMN.sub(" ", line).lower()
    residual = [word for word in re.findall(r"[a-z]{2,}", rest) if word not in _HEADER_FILLER]
    if len(residual) > 2:
        return None  # prose that mentions periods, not a table header
    columns = []
    for match in matches:
        text = re.sub(r"\s+", " ", match.group(0)).strip()
        columns.append({"label": text, "change": match.lastgroup == "change",
                        "period_end": parse_period_end(text)})
    return columns


def _hint_columns(period_hint):
    if period_hint is None:
        return None
    if isinstance(period_hint, dict):
        columns = []
        for role in ("current", "prior"):
            if role in period_hint:
                value = period_hint[role]
                columns.append({"label": role, "change": False,
                                "period_end": parse_period_end(value) if value else None})
        return columns or None
    if isinstance(period_hint, (list, tuple)):
        return [{"label": str(item), "change": False, "period_end": parse_period_end(item)}
                for item in period_hint] or None
    raise ValueError("period_hint must be a list of column labels or a mapping with current/prior")


_DEFAULT_COLUMNS = (
    [{"label": "current", "change": False, "period_end": None}],
    [{"label": "current", "change": False, "period_end": None},
     {"label": "prior", "change": False, "period_end": None}],
)

_RANGES = {"lcr_pct": (Decimal(0), Decimal(100000))}
_PCT_RANGE = (Decimal(0), Decimal(100))


# ---------------------------------------------------------------- parser

def parse_ratio_disclosure(text, period_hint=None):
    """Pull ratio rows from the plain text of a results filing.

    Returns ``{"rows", "unparsed", "headers", "parser"}``. Each row has
    ``metric``, ``value`` (percent), ``unit``, ``period_label`` (the column
    header when the text has one, otherwise ``current``/``prior`` or the
    hint's labels), ``period_end`` (a calendar date only when the column states
    one), ``column``, ``raw_value``, ``raw_line``, ``line_number`` and
    ``section_scope`` (standalone/consolidated when a heading above says so).

    ``period_hint`` labels columns when the text has no header above a line:
    a list of labels or ISO dates, or ``{"current": "YYYY-MM-DD", "prior": ...}``.
    A header found in the text takes precedence. Lines that name a tracked
    ratio but cannot be read without guessing go to ``unparsed`` with a reason.
    """
    hint = _hint_columns(period_hint)
    rows, unparsed, headers = [], [], []
    columns = None
    section = None
    carry = None  # a ratio label whose values sit on the next line (common in PDF text)
    for number, original in enumerate(str(text or "").splitlines(), start=1):
        line = original.replace("\u00a0", " ").replace("\t", " ").replace("|", " ").replace("\u2212", "-")
        line = re.sub(r"(?<=[A-Za-z)])\s*:\s+", " ", line).strip()
        if not line:
            continue
        label, cells = _split_values(line)
        raw_line, at = original.strip(), number
        if not label and cells and carry is not None:
            label = carry[0]
            raw_line, at = carry[2] + " " + raw_line, carry[1]
        carry = None
        metrics, reason = classify_label(label)

        def report(why, candidates=metrics, raw=raw_line, where=at):
            unparsed.append({"line_number": where, "raw_line": raw, "reason": why,
                             "candidates": list(candidates)})

        if not metrics and reason is None:
            found = _header_columns(line)
            if found:
                columns = found
                headers.append({"line_number": number, "columns": [item["label"] for item in found]})
            if len(line) <= 80:
                lowered = line.lower()
                standalone, consolidated = "standalone" in lowered, "consolidated" in lowered
                if standalone != consolidated:
                    section = "standalone" if standalone else "consolidated"
                elif standalone and consolidated:
                    section = None
            continue
        if reason is not None:
            if cells or _DECIMAL_OR_PCT.search(label):
                report(reason)
            elif len(label) <= 120:
                carry = (label, number, raw_line)  # values on the next line are reported, not dropped
            continue
        metric = metrics[0]
        if not cells:
            if _DECIMAL_OR_PCT.search(label):
                report("values_not_in_columns")
            elif len(label) <= 120:
                carry = (label, number, raw_line)
            continue
        has_pct = "%" in line
        if _AMOUNT.search(label):
            report("mixed_units" if has_pct else "amount_not_ratio")
            continue
        times_cells = [cell["times"] for cell in cells if not cell["missing"]]
        times = bool(_TIMES.search(label)) or any(times_cells)
        if any(times_cells) and not all(times_cells):
            report("mixed_units")
            continue
        if times and metric != "lcr_pct":
            report("times_unit_on_pct_metric")
            continue
        if times and has_pct:
            report("mixed_units")
            continue

        active = columns or hint
        if active is not None and len(cells) == len(active):
            layout = active
        elif active is None and len(cells) <= 2:
            layout = _DEFAULT_COLUMNS[len(cells) - 1]
        elif len(cells) == 1 and columns is None:
            layout = hint[:1]
        else:
            report("column_count_mismatch" if active is not None else "too_many_values_without_header")
            continue

        low, high = _RANGES.get(metric, _PCT_RANGE)
        problems = set()
        produced = []
        for position, (cell, column) in enumerate(zip(cells, layout)):
            if column["change"]:
                continue  # a change or variance column is not a period
            if cell["missing"]:
                problems.add("missing_value")
                continue
            value = cell["value"]
            if times:
                value = value * 100
            elif metric == "lcr_pct" and not has_pct and value < 10:
                problems.add("lcr_unit_ambiguous")  # could be a multiple; not marked as one
                continue
            if value < 0:
                problems.add("negative_ratio")
                continue
            if not low <= value <= high:
                problems.add("value_out_of_pct_range")
                continue
            row = {
                "metric": metric,
                "value": float(value),
                "unit": "pct",
                "period_label": column["label"],
                "period_end": column["period_end"],
                "column": position,
                "raw_value": cell["raw"],
                "raw_line": raw_line,
                "line_number": at,
                "section_scope": section,
            }
            if times:
                row["converted_from"] = "times"
            produced.append(row)
        if problems:
            report("+".join(sorted(problems)))
            if problems - {"missing_value"}:
                continue  # a unit or range doubt on one column puts the whole line in doubt
        rows.extend(produced)
    return {"rows": rows, "unparsed": unparsed, "headers": headers, "parser": PARSER_VERSION}


# ---------------------------------------------------------------- records

def to_comparatives(rows, entity, scope, source=None):
    """Turn parsed rows into watchlist history records for one issuer and statement scope.

    Rows that a heading in the filing places in the other statement scope are
    left out. Identical repeats collapse to one record; two different values
    for the same metric and period are both kept and marked ``conflict``.
    Every record is ``review_status: unreviewed`` until a person checks it.
    """
    if scope not in SCOPES:
        raise ValueError(f"statement scope must be one of {SCOPES}")
    if not isinstance(entity, str) or not re.match(r"^[a-z0-9][a-z0-9-]{1,99}$", entity):
        raise ValueError("entity must be a plain slug like example-nbfc")
    source = dict(source or {})
    receipt = {"url": source.get("url"), "sha256": source.get("sha256"),
               "retrieved_utc": source.get("retrieved_utc")}
    records = []
    seen = {}
    for row in rows:
        if row.get("section_scope") not in (None, scope):
            continue
        if row.get("metric") not in METRICS:
            continue
        period_key = row.get("period_end") or row.get("period_label")
        key = (row["metric"], period_key)
        record = {
            "entity": entity,
            "metric": row["metric"],
            "period_end": row.get("period_end"),
            "period_label": row.get("period_label"),
            "value": row["value"],
            "unit": "pct",
            "statement_scope": scope,
            "source": dict(receipt),
            "line_number": row.get("line_number"),
            "review_status": "unreviewed",
            "basis": "issuer results filing, key ratios (SEBI LODR Regulation 52(4)), parsed text",
        }
        earlier = seen.setdefault(key, [])
        if any(item["value"] == record["value"] for item in earlier):
            continue  # the same figure repeated, for example in a summary table
        if earlier:
            record["conflict"] = True
            for item in earlier:
                item["conflict"] = True
        earlier.append(record)
        records.append(record)
    return records


# ---------------------------------------------------------------- documents

class _TextCollector(HTMLParser):
    _BLOCK = frozenset("""address article aside blockquote br caption dd div dl dt figcaption footer form
    h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section table tbody td tfoot th thead tr ul""".split())
    _SKIP = frozenset(("script", "style", "noscript", "template", "head"))

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.skipping += 1
        elif tag in ("td", "th"):
            self.parts.append(" ")
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in ("td", "th"):
            self.parts.append(" ")
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data.replace("\n", " "))


def html_to_text(markup):
    """Plain text from HTML: one line per block or table row, cells separated by spaces."""
    if isinstance(markup, bytes):
        markup = markup.decode("utf-8", errors="replace")
    collector = _TextCollector()
    collector.feed(markup)
    collector.close()
    lines = (re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in "".join(collector.parts).splitlines())
    return "\n".join(line for line in lines if line)


def sniff_format(body):
    head = bytes(body[:1024]).lstrip()
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head[:1] == b"<" or b"<html" in head.lower():
        return "html"
    return "unknown"


def pdf_to_text(body, max_pages=300):
    """(text, page count) of a PDF, read with pypdf (imported here, installed only for PDF filings)."""
    from pypdf import PdfReader  # optional: the job installs a pinned pypdf only for PDF filings

    reader = PdfReader(io.BytesIO(body))
    if reader.is_encrypted:
        reader.decrypt("")
    pages = list(reader.pages)
    if len(pages) > max_pages:
        raise ValueError(f"PDF has {len(pages)} pages; the job reads at most {max_pages}")
    return "\n".join(page.extract_text() or "" for page in pages), len(pages)
