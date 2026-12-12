"""Prior-period comparatives for change rules, and a preset run that uses them.

The public monitor serves the current period for each metric. Its own change
block is often unavailable ("No comparable reviewed prior reporting period",
"Metric definition, statement scope or unit changed"), and the anonymous tier
withholds monitoring history, so a fresh overlay cannot fire a quarter-on-quarter
change rule until it has kept two passes a quarter apart.

This module closes that gap without guessing:

* ``seed_comparatives`` loads prior-period values that an issuer filings job
  read from the issuer's own filing. Each record is
  ``{entity, metric, period_end, value, unit, statement_scope,
  source: {url, sha256, retrieved_utc}}``. A record is refused when it would
  mix statement scopes or units inside one series, when its clocks are out of
  order, or when it would overwrite a different value already kept. Every
  seeded value keeps its source receipt.
* ``ComparableState`` is the overlay ``State`` with one stricter history: a
  change rule sees two values only when the prior value is for the quarter end
  immediately before the current served period, and both share metric id,
  statement scope and unit. Otherwise it sees one value, so the rule is
  ``unknown`` (insufficient history), never a false alert.
* ``run_preset`` renders a shipped preset, runs one overlay pass, and returns
  alert documents that carry the comparison they used. It posts signed
  webhooks only when a URL and secret are supplied; otherwise the alerts are
  returned for the caller to keep as files.

Nothing here reads the network except the public monitor read inside
``run_once`` and, when configured, the customer's own webhook.
"""

from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timezone
import json
import math
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from ..runtime.contracts import digest, encode
from . import AUTHORITY
from .loop import alert_body, fetch_record, run_once
from .ontology import ID
from .presets import load_preset, render
from .watch import SLUG, State, alert_key, check_url, post, secret_bytes, sign_webhook

SEED_SUMMARY_SCHEMA = "liquilens.comparative-seed-run.v1"
SEED_RECEIPT_SCHEMA = "liquilens.comparative-receipt.v1"
PRESET_RUN_SCHEMA = "liquilens.overlay-preset-run.v1"
SCOPES = ("standalone", "consolidated")
UNIT_SYNONYMS = {"%": "percent", "pct": "percent", "per cent": "percent", "percentage": "percent"}
REQUIRED = ("entity", "metric", "period_end", "value", "unit", "statement_scope", "source")
SOURCE_REQUIRED = ("url", "sha256", "retrieved_utc")
SOURCE_OPTIONAL = ("bytes",)
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
QUARTER_ENDS = {(3, 31), (6, 30), (9, 30), (12, 31)}
MAX_RECORDS = 50_000
REDACTED_URL = "configured-at-run-time"


# --- small helpers -----------------------------------------------------------

def normalize_unit(unit):
    text = " ".join(str(unit).split()).casefold()
    return UNIT_SYNONYMS.get(text, text)


def scope_of(metric):
    """The served statement scope, or the scope its metric id ends with."""
    scope = metric.get("scope")
    if isinstance(scope, str) and scope.strip():
        return scope.strip().casefold()
    metric_id = str(metric.get("metric_id") or "")
    for name in SCOPES:
        if metric_id.endswith("_" + name):
            return name
    return None


def previous_quarter_end(period_end):
    """The quarter end immediately before ``period_end``, or None when it is not a quarter end."""
    try:
        day = date.fromisoformat(str(period_end)[:10])
    except ValueError:
        return None
    if (day.month, day.day) not in QUARTER_ENDS:
        return None
    month, year = day.month - 3, day.year
    if month <= 0:
        month, year = month + 12, year - 1
    return date(year, month, 31 if month in (3, 12) else 30).isoformat()


def _moment(value):
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def _stamp(now):
    return now.isoformat().replace("+00:00", "Z")


def subject_keys(subject, slug):
    """History keys for one served record: its canonical id and its review slug."""
    keys = []
    if isinstance(subject, str) and subject:
        keys.append(subject)
    if isinstance(slug, str) and SLUG.match(slug):
        keys.append("review_slug:" + slug)
    return keys


# --- the comparatives file ---------------------------------------------------

def load_comparatives(value):
    """Records from a list, or from an object with a ``records`` list (an issuer filings job result)."""
    if isinstance(value, (str, Path)):
        value = json.loads(Path(value).read_text(encoding="utf-8"))
    ignored = []
    if isinstance(value, dict):
        ignored = sorted(set(value) - {"records", "schema"})
        value = value.get("records")
    if not isinstance(value, list):
        raise ValueError("comparatives must be a list of records or an object with a records list")
    if len(value) > MAX_RECORDS:
        raise ValueError(f"comparatives exceed {MAX_RECORDS} records; split the file")
    return value, ignored


def entity_key(entity, snapshot=None):
    """A canonical id, or ``review_slug:<slug>``. Names resolve only through a snapshot, exactly."""
    if not isinstance(entity, str) or not entity.strip():
        raise ValueError("entity is required")
    entity = entity.strip()
    if ID.match(entity):
        if snapshot is not None and snapshot.get(entity) is None:
            raise ValueError(f"canonical id {entity} is not in the snapshot")
        return entity
    if snapshot is not None:
        found = snapshot.resolve(entity)
        if found["status"] == "resolved":
            return found["id"]
        if found["status"] in ("ambiguous", "conflict"):
            raise ValueError(f"entity {entity!r} is {found['status']} in the snapshot; never guessed")
    if SLUG.match(entity):
        return "review_slug:" + entity
    raise ValueError(f"entity {entity!r} is not a canonical id or review slug; pass a snapshot to resolve names")


def series_for(metric, scope, series=None):
    """Return (series id, spec). (None, None) means the metric is not part of the preset."""
    if not isinstance(metric, str) or not metric.strip():
        raise ValueError("metric is required")
    metric = metric.strip()
    for name in SCOPES:
        if metric.endswith("_" + name) and name != scope:
            raise ValueError(f"metric {metric} names the {name} scope but statement_scope is {scope}")
    if series is None:
        return (metric if metric.endswith("_" + scope) else f"{metric}_{scope}"), None
    for metric_id, spec in series.items():
        if metric == metric_id or metric in spec.get("seed_metric_names", ()):
            if spec["statement_scope"] != scope:
                raise ValueError(f"series {metric_id} is {spec['statement_scope']}; this record is {scope}. "
                                 "Statement scopes are never mixed")
            return metric_id, spec
    return None, None


def check_record(raw, *, series=None, snapshot=None, now):
    """One normalized record, None when it is outside the preset, or ValueError with the reason."""
    if not isinstance(raw, dict):
        raise ValueError("record is not an object")
    missing = [name for name in REQUIRED if raw.get(name) in (None, "")]
    if missing:
        raise ValueError(f"missing {missing}")
    scope = str(raw["statement_scope"]).strip().casefold()
    if scope not in SCOPES:
        raise ValueError(f"statement_scope must be one of {SCOPES}, not {raw['statement_scope']!r}")
    metric_id, spec = series_for(raw["metric"], scope, series)
    if metric_id is None:
        return None
    value = raw["value"]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("value must be a finite number")
    if not isinstance(raw["unit"], str):
        raise ValueError("unit must be text")
    unit = normalize_unit(raw["unit"])
    if spec is not None and unit != spec["unit"]:
        raise ValueError(f"unit {raw['unit']!r} differs from the {metric_id} series unit {spec['unit']!r}. "
                         "Units are never mixed or converted")
    try:
        period = date.fromisoformat(str(raw["period_end"]))
    except ValueError:
        raise ValueError(f"period_end {raw['period_end']!r} is not a YYYY-MM-DD date") from None
    source = raw["source"]
    if not isinstance(source, dict):
        raise ValueError("source must be an object with url, sha256 and retrieved_utc")
    if [name for name in SOURCE_REQUIRED if not source.get(name)]:
        raise ValueError(f"source needs {list(SOURCE_REQUIRED)}")
    parts = urlsplit(str(source["url"]))
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("source.url must be an https URL without credentials")
    sha = str(source["sha256"]).strip().lower()
    if not SHA256.match(sha):
        raise ValueError("source.sha256 must be 64 hex characters")
    retrieved = _moment(source["retrieved_utc"])
    if retrieved is None:
        raise ValueError("source.retrieved_utc must be an ISO time with a zone")
    if period > now.date():
        raise ValueError(f"period_end {period} is after this run")
    if retrieved.date() < period:
        raise ValueError("source was retrieved before its period ended")
    if retrieved > now:
        raise ValueError("source.retrieved_utc is later than this run")
    clean_source = {"url": str(source["url"]), "sha256": sha,
                    "retrieved_utc": retrieved.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")}
    for name in SOURCE_OPTIONAL:
        if name in source:
            clean_source[name] = source[name]
    return {"entity": raw["entity"].strip() if isinstance(raw["entity"], str) else raw["entity"],
            "subject": entity_key(raw["entity"], snapshot), "metric": str(raw["metric"]).strip(),
            "metric_id": metric_id, "period_end": period.isoformat(), "value": float(value),
            "unit": unit, "statement_scope": scope, "source": clean_source}


# --- state -------------------------------------------------------------------

class ComparableState(State):
    """Overlay state whose history only pairs comparable values for the previous quarter end."""

    def __init__(self, path, *, series=None):
        super().__init__(path)
        with closing(self.connect()) as db, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS observation_basis (subject TEXT, metric_id TEXT, period_end TEXT,
                unit TEXT, statement_scope TEXT, origin TEXT, seed_receipt_id TEXT,
                PRIMARY KEY (subject, metric_id, period_end));
            CREATE TABLE IF NOT EXISTS seed_receipts (receipt_id TEXT PRIMARY KEY, subject TEXT, metric_id TEXT,
                period_end TEXT, seeded_at TEXT, body BLOB);
            """)
        self.series = dict(series or {})
        self.reset()

    def reset(self):
        self._pending = {}
        self.diagnostics = {}
        self.basis_problems = {}
        self.superseded = []

    @staticmethod
    def _rows(db, keys, metric_id, period_end):
        if not keys:
            return []
        marks = ",".join("?" * len(keys))
        rows = db.execute(
            "SELECT o.subject, o.value, o.observation_id, b.unit, b.statement_scope, b.origin, b.seed_receipt_id "
            "FROM observations o LEFT JOIN observation_basis b ON b.subject=o.subject AND "
            "b.metric_id=o.metric_id AND b.period_end=o.period_end "
            f"WHERE o.subject IN ({marks}) AND o.metric_id=? AND o.period_end=?",
            (*keys, metric_id, period_end)).fetchall()
        order = {key: index for index, key in enumerate(keys)}
        rank = {"monitor": 0, "seed": 1}
        return sorted(rows, key=lambda row: (rank.get(row[5], 2), order[row[0]]))

    def seed_receipt(self, receipt_id):
        with closing(self.connect()) as db:
            row = db.execute("SELECT body FROM seed_receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def remember(self, subject, record, seen_at, broken=()):
        keys = subject_keys(subject, record.get("slug"))
        if not keys:
            return super().remember(subject, record, seen_at, broken)
        primary, current, problems = keys[0], {}, {}
        with closing(self.connect()) as db, db:
            for metric in record.get("metrics") or []:
                value, metric_id, period = metric.get("value"), metric.get("metric_id"), metric.get("period_end")
                if (metric.get("observation_id") in broken or isinstance(value, bool)
                        or not isinstance(value, (int, float)) or not isinstance(metric_id, str)
                        or not isinstance(period, str)):
                    continue
                unit = normalize_unit(metric["unit"]) if isinstance(metric.get("unit"), str) else None
                scope = scope_of(metric)
                spec = self.series.get(metric_id)
                if spec and (unit, scope) != (spec["unit"], spec["statement_scope"]):
                    problems[metric_id] = (f"served unit {unit!r} and scope {scope!r} differ from the series "
                                           f"({spec['unit']!r}, {spec['statement_scope']!r})")
                for row in self._rows(db, [primary], metric_id, period):
                    if row[5] == "seed":  # the served value replaces a seeded one for the same period
                        db.execute("DELETE FROM observations WHERE subject=? AND metric_id=? AND period_end=?",
                                   (primary, metric_id, period))
                        db.execute("DELETE FROM observation_basis WHERE subject=? AND metric_id=? AND period_end=?",
                                   (primary, metric_id, period))
                        self.superseded.append({"subject": primary, "metric_id": metric_id, "period_end": period,
                                                "seeded_value": row[1], "served_value": float(value),
                                                "seed_receipt_id": row[6]})
                db.execute("INSERT OR IGNORE INTO observations VALUES (?,?,?,?,?,?)",
                           (primary, metric_id, period, float(value), metric.get("observation_id"), seen_at))
                db.execute("INSERT OR IGNORE INTO observation_basis VALUES (?,?,?,?,?,?,?)",
                           (primary, metric_id, period, unit, scope, "monitor", None))
                if metric.get("status") == "current":
                    current[metric_id] = period
        self._pending[subject] = (keys, current)
        self.basis_problems[primary] = problems
        return None

    def history(self, subject):
        pending = self._pending.pop(subject, None)
        if pending is None:
            return super().history(subject)
        keys, current = pending
        problems = self.basis_problems.get(keys[0], {})
        diagnostics, series = {}, {}
        with closing(self.connect()) as db:
            for metric_id in (sorted(self.series) if self.series else sorted(current)):
                entry, points = self._compare(db, keys, metric_id, current.get(metric_id), problems.get(metric_id))
                diagnostics[metric_id] = entry
                if points:
                    series[metric_id] = points
        self.diagnostics[keys[0]] = diagnostics
        return series

    def _view(self, row, period):
        view = {"period_end": period, "value": row[1], "observation_id": row[2], "origin": row[5] or "unrecorded",
                "unit": row[3], "statement_scope": row[4]}
        if row[5] == "seed":
            receipt = self.seed_receipt(row[6]) or {}
            view.update(seed_receipt_id=row[6], source=receipt.get("source"), seeded_as=receipt.get("subject"))
        return view

    def _compare(self, db, keys, metric_id, period, problem):
        def entry(status, reason, current=None, prior=None, delta=None):
            return {"metric_id": metric_id, "status": status, "reason": reason, "current": current,
                    "prior": prior, "delta": delta}

        if period is None:
            return entry("no_current_value", "the record has no current, clock-valid served value for this series"), []
        rows = self._rows(db, keys[:1], metric_id, period)
        if not rows:
            return entry("no_current_value", "the served value was not kept"), []
        cur = rows[0]
        current = self._view(cur, period)
        points = [(period, cur[1], cur[2])]
        if problem:
            return entry("not_comparable", problem, current), points
        prior_period = previous_quarter_end(period)
        if prior_period is None:
            return entry("insufficient_history", f"period {period} is not a quarter end", current), points
        found = self._rows(db, keys, metric_id, prior_period)
        if not found:
            return entry("insufficient_history",
                         f"no {prior_period} value in local history; an earlier pass or a seeded comparative "
                         "from the issuer's filing supplies it", current), points
        best = [row for row in found if row[5] == found[0][5]]
        if len({row[1] for row in best}) > 1:
            return entry("insufficient_history", f"local history holds conflicting {prior_period} values",
                         current), points
        prior_row = best[0]
        prior = self._view(prior_row, prior_period)
        if prior_row[3] is None or prior_row[4] is None:
            return entry("not_comparable", "the prior value has no recorded unit or statement scope",
                         current, prior), points
        if (prior_row[3], prior_row[4]) != (cur[3], cur[4]):
            return entry("not_comparable", f"prior is {prior_row[3]}/{prior_row[4]}, current is {cur[3]}/{cur[4]}; "
                         "never compared", current, prior), points
        delta = round(cur[1] - prior_row[1], 10)
        return (entry("compared", f"{metric_id} {prior_period} to {period}", current, prior, delta),
                [(prior_period, prior_row[1], prior_row[2])] + points)


# --- seeding -----------------------------------------------------------------

def seed_comparatives(state, records, *, series=None, snapshot=None, now=None, dry_run=False):
    """Load prior-period comparatives into ``state``. Returns what was seeded, skipped and refused."""
    if not isinstance(state, ComparableState):
        raise ValueError("seeding needs a ComparableState so each value keeps its scope, unit and source")
    now = now or datetime.now(timezone.utc)
    stamp = _stamp(now)
    records, ignored = load_comparatives(records)
    refused, skipped, candidates = [], [], []

    def label(raw):
        return {name: raw.get(name) for name in ("entity", "metric", "period_end")} if isinstance(raw, dict) else {}

    extra = set()
    for index, raw in enumerate(records):
        try:
            clean = check_record(raw, series=series, snapshot=snapshot, now=now)
        except ValueError as exc:
            refused.append(dict(label(raw), index=index, reason=str(exc)))
            continue
        extra |= set(raw) - set(REQUIRED)
        if clean is None:
            skipped.append(dict(label(raw), index=index, reason="not a series of this preset"))
            continue
        candidates.append((index, raw, clean))

    # inside the file: one unit per series, one value per period
    units, values = {}, {}
    for index, raw, clean in candidates:
        units.setdefault((clean["subject"], clean["metric_id"]), set()).add(clean["unit"])
        values.setdefault((clean["subject"], clean["metric_id"], clean["period_end"]), set()).add(clean["value"])
    kept, seen = [], set()
    for index, raw, clean in candidates:
        series_key = (clean["subject"], clean["metric_id"])
        period_key = series_key + (clean["period_end"],)
        if len(units[series_key]) > 1:
            refused.append(dict(label(raw), index=index,
                                reason=f"units differ within one series: {sorted(units[series_key])}"))
        elif len(values[period_key]) > 1:
            refused.append(dict(label(raw), index=index, reason="the file holds conflicting values for this period"))
        elif period_key in seen:
            skipped.append(dict(label(raw), index=index, reason="duplicate of an earlier record"))
        else:
            seen.add(period_key)
            kept.append((index, raw, clean))

    seeded = []
    with closing(state.connect()) as db, db:
        for index, raw, clean in kept:
            subject, metric_id, period = clean["subject"], clean["metric_id"], clean["period_end"]
            bases = db.execute("SELECT DISTINCT unit, statement_scope FROM observation_basis WHERE subject=? "
                               "AND metric_id=? AND unit IS NOT NULL", (subject, metric_id)).fetchall()
            clash = [basis for basis in bases if tuple(basis) != (clean["unit"], clean["statement_scope"])]
            if clash:
                refused.append(dict(label(raw), index=index, reason=f"local history keeps {metric_id} as "
                                    f"{clash[0][0]}/{clash[0][1]}; this record is {clean['unit']}/"
                                    f"{clean['statement_scope']}. Never mixed"))
                continue
            existing = state._rows(db, [subject], metric_id, period)
            if existing:
                row = existing[0]
                if row[5] == "seed" and row[1] == clean["value"]:
                    skipped.append(dict(label(raw), index=index, reason="already seeded"))
                elif row[5] == "seed":
                    refused.append(dict(label(raw), index=index, reason=f"local history already holds a different "
                                        f"seeded value ({row[1]}); seeds never overwrite"))
                else:
                    note = "" if row[1] == clean["value"] else f" (served {row[1]}, seed {clean['value']})"
                    skipped.append(dict(label(raw), index=index,
                                        reason="the monitor already served this period; its value is kept" + note))
                continue
            body = {"schema": SEED_RECEIPT_SCHEMA, "subject": subject, "entity": clean["entity"],
                    "metric": clean["metric"], "metric_id": metric_id, "period_end": period,
                    "value": clean["value"], "unit": clean["unit"], "statement_scope": clean["statement_scope"],
                    "source": clean["source"], "authority": dict(AUTHORITY)}
            receipt_id = digest(body)[:32]
            body.update(receipt_id=receipt_id, seeded_at=stamp)
            seeded.append({"subject": subject, "metric_id": metric_id, "period_end": period,
                           "value": clean["value"], "receipt_id": receipt_id})
            if dry_run:
                continue
            db.execute("INSERT INTO observations VALUES (?,?,?,?,?,?)",
                       (subject, metric_id, period, clean["value"], "seed:" + receipt_id, stamp))
            db.execute("INSERT INTO observation_basis VALUES (?,?,?,?,?,?,?)",
                       (subject, metric_id, period, clean["unit"], clean["statement_scope"], "seed", receipt_id))
            db.execute("INSERT OR REPLACE INTO seed_receipts VALUES (?,?,?,?,?,?)",
                       (receipt_id, subject, metric_id, period, stamp, encode(body)))
    return {"schema": SEED_SUMMARY_SCHEMA, "seeded_at": stamp, "dry_run": dry_run, "records": len(records),
            "seeded": seeded, "skipped": sorted(skipped, key=lambda item: item["index"]),
            "refused": sorted(refused, key=lambda item: item["index"]),
            "ignored_fields": sorted(set(ignored) | extra), "authority": dict(AUTHORITY)}


# --- delivery without storing the endpoint ------------------------------------

def deliver_to(state, url, secret, *, now=None, sender=None):
    """Send everything due in the outbox to ``url``. The outbox never stores the URL itself."""
    sender = sender or post
    check_url(url)
    secret_bytes(secret)
    now = time.time() if now is None else now
    results = []
    for message_id, _stored, body, _attempts in state.pending(now):
        headers = sign_webhook(message_id, int(now), body, secret)
        try:
            ok = bool(sender(url, body, headers))
            error = None if ok else "non-2xx answer"
        except Exception as exc:  # network failures are retried, never raised
            ok, error = False, f"{type(exc).__name__}: {exc}"
        state.mark(message_id, now=now, delivered=ok, error=error)
        results.append({"message_id": message_id, "delivered": ok, "error": error})
    return results


# --- one preset pass ---------------------------------------------------------

def run_preset(preset="nbfc_quarterly", *, state, key, key_id, institutions=None, params=None, snapshot=None,
               fetch=None, now=None, webhook_url=None, secret=None, sender=None):
    """One overlay pass with a preset. Alerts post only when both ``webhook_url`` and ``secret`` are given."""
    fetch = fetch or fetch_record
    sender = sender or post
    preset = load_preset(preset)
    watchlist, effective = render(preset, institutions=institutions, params=params)
    if not isinstance(state, ComparableState):
        state = ComparableState(state, series=preset["series"])
    state.series = dict(preset["series"])
    state.reset()
    if webhook_url:
        check_url(webhook_url)
    if secret:
        secret_bytes(secret)
    now = now or datetime.now(timezone.utc)
    run = run_once(watchlist, state=state, key=key, key_id=key_id, snapshot=snapshot, fetch=fetch, now=now)
    rules = {rule["id"]: rule for rule in watchlist["rules"]}
    alerts, suppressed, comparisons = [], [], {}
    for subject in run["subjects"]:
        if not subject.get("receipt_id"):
            continue
        primary = subject_keys(subject.get("canonical_id"), subject.get("slug"))[0]
        diagnostics = state.diagnostics.get(primary, {})
        comparisons[subject["slug"]] = diagnostics
        if not subject["new_alerts"]:
            continue
        receipt = state.receipt(subject["receipt_id"])
        results = {item["rule_id"]: item for item in receipt["partitions"]["public"]["rules"]}
        for rule_id in subject["new_alerts"]:
            rule, result = rules[rule_id], results[rule_id]
            problem = state.basis_problems.get(primary, {}).get(rule.get("metric"))
            if problem:
                suppressed.append({"slug": subject["slug"], "rule_id": rule_id, "reason": problem})
                continue
            body = json.loads(alert_body(watchlist, receipt["subject"], result, receipt, run["ran_at"], "public"))
            body["preset"] = {"name": preset["preset"], "parameters": effective}
            if rule["type"] == "change":
                body["comparison"] = diagnostics.get(rule["metric"])
            alerts.append((alert_key(watchlist["name"], result, subject.get("canonical_id")), body))
    if webhook_url and secret:
        for akey, body in alerts:
            state.enqueue("msg_" + akey[:32], akey, REDACTED_URL, encode(body), now.timestamp())
        deliveries = deliver_to(state, webhook_url, secret, now=now.timestamp(), sender=sender)
        delivery = {"mode": "webhook", "deliveries": deliveries}
    else:
        missing = [name for name, value in (("webhook url", webhook_url), ("webhook secret", secret)) if not value]
        delivery = {"mode": "artifact_only", "deliveries": [],
                    "reason": f"no {' or '.join(missing)}; alerts are returned, not posted"}
    delivery["outbox"] = state.outbox_counts()
    notes = {name: {"note": spec.get("note"), "source": spec.get("source"), "source_status": spec.get("source_status")}
             for name, spec in preset["parameters"].items() if "source_status" in spec}
    return {"schema": PRESET_RUN_SCHEMA, "preset": preset["preset"], "watchlist": watchlist["name"],
            "ran_at": run["ran_at"], "parameters": effective, "parameter_notes": notes,
            "comparison_basis": preset["comparison"]["basis"], "run": run, "comparisons": comparisons,
            "alerts": [body for _, body in alerts], "suppressed": suppressed,
            "superseded_seeds": list(state.superseded), "delivery": delivery, "authority": dict(AUTHORITY)}


def report_markdown(result):
    """A short plain-text report for a job summary. Figures only as served or seeded."""
    lines = [f"# {result['preset']} run at {result['ran_at']}", "",
             f"Delivery: {result['delivery']['mode']}. New alerts: {len(result['alerts'])}. "
             f"Suppressed: {len(result['suppressed'])}.", "",
             "| Institution | Status | Fired | New alerts | Unknown |", "|---|---|---|---|---|"]
    for subject in result["run"]["subjects"]:
        lines.append("| {} | {} | {} | {} | {} |".format(
            subject.get("slug") or subject.get("institution"), subject.get("status"),
            ", ".join(subject.get("fired", [])) or "-", ", ".join(subject.get("new_alerts", [])) or "-",
            ", ".join(subject.get("unknown", [])) or "-"))
    lines += ["", "| Institution | Series | Comparison | Reason |", "|---|---|---|---|"]
    for slug, diagnostics in sorted(result["comparisons"].items()):
        for metric_id, entry in sorted(diagnostics.items()):
            lines.append(f"| {slug} | {metric_id} | {entry['status']} | {entry['reason']} |")
    lines += ["", "Thresholds: " + ", ".join(f"{name} {value:g}" for name, value in sorted(result["parameters"].items())),
              "", "Floors are defaults; the reviewer confirms the applicable floor per NBFC layer. "
              "Research and review material only: no score, rating or credit decision.", ""]
    return "\n".join(lines)


__all__ = ["ComparableState", "PRESET_RUN_SCHEMA", "check_record", "deliver_to", "entity_key", "load_comparatives",
           "previous_quarter_end", "report_markdown", "run_preset", "seed_comparatives"]
