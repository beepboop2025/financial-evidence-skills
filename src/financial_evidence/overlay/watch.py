"""Watchlists, deterministic rules, local state and signed webhooks.

A watchlist names up to 100 institutions (review slugs or canonical ids) and a
set of rules. Every rule is deterministic and returns ``fired``, ``not_fired``
or ``unknown``. Missing, stale or clock-broken evidence is ``unknown``: it is
never read as calm.

State lives in one local SQLite file: metric history (for change rules),
alerts already raised (so a rule fires once per new piece of evidence) and an
outbox of webhooks with retries. Webhooks follow the Standard Webhooks scheme:
``webhook-id``, ``webhook-timestamp`` and ``webhook-signature: v1,<base64>``.
"""

from __future__ import annotations

import base64
from contextlib import closing
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlsplit
import urllib.request

from ..runtime.contracts import digest, encode
from .ontology import ID

SCHEMA = "liquilens.watchlist.v1"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,99}\Z")
RULE_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
OPS = {">": lambda a, b: a > b, ">=": lambda a, b: a >= b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b}
RULES = {
    "threshold": {"metric", "op", "value"},
    "change": {"metric", "op", "value"},
    "sequential_change": {"metric"},
    "warning": {"kind"},
    "staleness": set(),
    "gap": {"category"},
    "status": {"statuses"},
    "exposure": {"measure", "op", "value"},
}
OPTIONAL = {"id", "type", "requires", "max_age_days", "statuses", "min_history"}
PRIVATE_RULES = {"exposure"}
MAX_ATTEMPTS = 8


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value in (float("inf"), float("-inf")):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def load_watchlist(value):
    if isinstance(value, (str, Path)):
        value = json.loads(Path(value).read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("schema") != SCHEMA:
        raise ValueError(f"watchlist must declare schema {SCHEMA}")
    unknown = set(value) - {"schema", "name", "institutions", "rules", "limits", "delivery"}
    if unknown:
        raise ValueError(f"unknown watchlist fields: {sorted(unknown)}")
    if not isinstance(value.get("name"), str) or not RULE_ID.match(value["name"]):
        raise ValueError("watchlist.name must be lower-case letters, digits, - or _")
    institutions = value.get("institutions")
    if not isinstance(institutions, list) or not 1 <= len(institutions) <= 100 or len(set(institutions)) != len(institutions):
        raise ValueError("watchlist.institutions lists 1 to 100 unique slugs or canonical ids")
    for item in institutions:
        if not isinstance(item, str) or not (SLUG.match(item) or ID.match(item)):
            raise ValueError(f"not a review slug or canonical id: {item!r}")
    rules = value.get("rules")
    if not isinstance(rules, list) or not rules:
        raise ValueError("watchlist.rules must list at least one rule")
    ids = set()
    for rule in rules:
        kind = rule.get("type") if isinstance(rule, dict) else None
        if kind not in RULES:
            raise ValueError(f"unknown rule type: {kind!r}")
        if not RULE_ID.match(str(rule.get("id", ""))) or rule["id"] in ids:
            raise ValueError(f"rule ids must be unique and lower-case: {rule.get('id')!r}")
        ids.add(rule["id"])
        missing = RULES[kind] - set(rule)
        extra = set(rule) - RULES[kind] - OPTIONAL
        if missing or extra:
            raise ValueError(f"rule {rule['id']}: missing {sorted(missing)}, unexpected {sorted(extra)}")
        if "op" in rule and rule["op"] not in OPS:
            raise ValueError(f"rule {rule['id']}: op must be one of {sorted(OPS)}")
        if "value" in rule:
            _number(rule["value"], f"rule {rule['id']} value")
        if kind == "status" and (not isinstance(rule["statuses"], list) or not rule["statuses"]):
            raise ValueError(f"rule {rule['id']}: statuses lists the row statuses that fire")
    for rule in rules:
        for required in rule.get("requires", []):
            if required not in ids or required == rule["id"]:
                raise ValueError(f"rule {rule['id']}: requires an unknown rule {required!r}")
    limits = value.get("limits", {})
    if not isinstance(limits, dict) or set(limits) - {"max_book_age_days", "max_metric_age_days"}:
        raise ValueError("limits accepts max_book_age_days and max_metric_age_days")
    delivery = value.get("delivery")
    if delivery is not None:
        if not isinstance(delivery, dict) or set(delivery) - {"url", "secret_env", "key_id", "receipt_scope"}:
            raise ValueError("delivery accepts url, secret_env, key_id and receipt_scope")
        check_url(delivery.get("url", ""))
        if delivery.get("receipt_scope", "public") not in ("public", "full"):
            raise ValueError("delivery.receipt_scope is public or full")
    return value


def check_url(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        raise ValueError("webhook url must be https (plain http only to this machine)")
    if parts.username or parts.password or parts.fragment:
        raise ValueError("webhook url must not carry credentials or a fragment")
    return url


# --- rules -------------------------------------------------------------------

def outcome(rule, state, reason, evidence=None, value=None):
    return {"rule_id": rule["id"], "type": rule["type"], "state": state, "reason": reason,
            "evidence": sorted(set(evidence or [])), "value": value}


def usable(metric, checks):
    """A metric value counts only if it is current and its clocks passed."""
    if metric.get("observation_id") in checks.get("broken_observations", ()):
        return False, "metric clocks failed their order check"
    if metric.get("status") != "current":
        return False, f"metric status is {metric.get('status')!r}, not current"
    if not isinstance(metric.get("value"), (int, float)) or isinstance(metric.get("value"), bool):
        return False, "metric has no numeric value"
    return True, ""


def evaluate_public(rule, record, checks, history):
    metrics = {item.get("metric_id"): item for item in record.get("metrics") or []}
    kind = rule["type"]
    if kind == "threshold":
        metric = metrics.get(rule["metric"])
        if metric is None:
            return outcome(rule, "unknown", f"{rule['metric']} is not reported for this institution")
        ok, why = usable(metric, checks)
        if not ok:
            return outcome(rule, "unknown", why, [metric.get("observation_id")])
        fired = OPS[rule["op"]](float(metric["value"]), float(rule["value"]))
        return outcome(rule, "fired" if fired else "not_fired",
                       f"{rule['metric']} {metric['value']} {rule['op']} {rule['value']}" if fired else "inside the threshold",
                       [metric["observation_id"]], metric["value"])
    if kind in ("change", "sequential_change"):
        series = history.get(rule["metric"], [])
        if kind == "change":
            if len(series) < 2:
                return outcome(rule, "unknown", "needs two reported periods for this metric")
            (_, before, _), (period, after, observation) = series[-2], series[-1]
            delta = round(after - before, 10)
            fired = OPS[rule["op"]](delta, float(rule["value"]))
            return outcome(rule, "fired" if fired else "not_fired",
                           f"{rule['metric']} moved {delta:+g} to period {period}", [observation], delta)
        return sequential(rule, series)
    if kind == "warning":
        hits = [item for item in record.get("warnings") or [] if item.get("kind") == rule["kind"]]
        evidence = [item.get("alert_id") or item.get("observation_id") for item in hits]
        return outcome(rule, "fired" if hits else "not_fired",
                       f"{len(hits)} served {rule['kind']} warning(s)" if hits else "no served warning of this kind",
                       [item for item in evidence if item])
    if kind == "staleness":
        limit = rule.get("max_age_days")
        stale = [item for item in metrics.values() if item.get("status") == "overdue"
                 or (limit is not None and isinstance(item.get("age_days"), int) and item["age_days"] > limit)]
        if not metrics:
            return outcome(rule, "fired", "no current metrics at all; evidence is absent, not calm")
        return outcome(rule, "fired" if stale else "not_fired",
                       f"{len(stale)} metric(s) overdue or older than allowed" if stale else "all metrics inside their freshness limits",
                       [item.get("observation_id") for item in stale if item.get("observation_id")])
    if kind == "gap":
        statuses = set(rule.get("statuses") or ["insufficient_visibility"])
        hits = [item for item in record.get("categories") or [] if item.get("id") == rule["category"]]
        if not hits:
            return outcome(rule, "unknown", f"category {rule['category']!r} is not in this record")
        state = hits[0].get("status")
        return outcome(rule, "fired" if state in statuses else "not_fired",
                       f"{rule['category']} is {state}", [f"{rule['category']}:{state}"])
    if kind == "status":
        state = record.get("status")
        return outcome(rule, "fired" if state in rule["statuses"] else "not_fired",
                       f"row status is {state}", [f"status:{state}"])
    raise ValueError(f"{kind} is not a public rule")


def sequential(rule, series):
    """Descriptive change monitoring through noisefloor, when it is installed."""
    try:
        from noisefloor.change import scan
    except ImportError:
        return outcome(rule, "unknown", "noisefloor is not installed; pip install noisefloor")
    values = [value for _, value, _ in series]
    minimum = max(int(rule.get("min_history", 9)), 9)
    if len(values) < minimum:
        return outcome(rule, "unknown", f"needs {minimum} reported periods; has {len(values)}")
    reading = scan(values)
    state = "fired" if reading["state"] == "changed" else "not_fired"
    return outcome(rule, state, f"noisefloor (descriptive, not an e-value): {reading['reading']}",
                   [series[-1][2]], reading["monitoring_statistic"])


def evaluate_private(rule, rows, fired_public):
    if rule.get("requires") and not set(rule["requires"]) & fired_public:
        return outcome(rule, "not_fired", "none of its required rules fired")
    values = [row["measures"].get(rule["measure"]) for row in rows]
    if not rows:
        return outcome(rule, "not_fired", "no private rows joined to this institution")
    if any(value is None for value in values):
        return outcome(rule, "unknown", f"{sum(v is None for v in values)} joined row(s) lack {rule['measure']}")
    total = sum(values)
    fired = OPS[rule["op"]](total, float(rule["value"]))
    return outcome(rule, "fired" if fired else "not_fired",
                   f"{rule['measure']} across {len(rows)} row(s) {rule['op']} {rule['value']}" if fired
                   else "aggregate inside the limit", [row["local_key"] for row in rows], total)


def gate(rules, results):
    """Apply ``requires`` to public rules: a gated rule only stands when a requirement fired."""
    fired = {item["rule_id"] for item in results if item["state"] == "fired"}
    by_id = {rule["id"]: rule for rule in rules}
    for item in results:
        needs = by_id[item["rule_id"]].get("requires")
        if needs and item["state"] == "fired" and not set(needs) & fired:
            item["state"], item["reason"] = "not_fired", "none of its required rules fired"
    return results


# --- state -------------------------------------------------------------------

class State:
    """One local SQLite file: metric history, raised alerts, the webhook outbox and receipts."""

    def __init__(self, path):
        self.path = str(path)
        with closing(self.connect()) as db, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS observations (subject TEXT, metric_id TEXT, period_end TEXT,
                value REAL, observation_id TEXT, first_seen TEXT, PRIMARY KEY (subject, metric_id, period_end));
            CREATE TABLE IF NOT EXISTS alerts (alert_key TEXT PRIMARY KEY, watchlist TEXT, rule_id TEXT,
                subject TEXT, receipt_id TEXT, first_seen TEXT);
            CREATE TABLE IF NOT EXISTS outbox (message_id TEXT PRIMARY KEY, alert_key TEXT, url TEXT,
                body BLOB, created_at REAL, next_attempt_at REAL, attempts INTEGER DEFAULT 0,
                delivered_at REAL, last_error TEXT);
            CREATE TABLE IF NOT EXISTS receipts (receipt_id TEXT PRIMARY KEY, subject TEXT,
                issued_at TEXT, body BLOB);
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def remember(self, subject, record, seen_at, broken=()):
        with closing(self.connect()) as db, db:
            for metric in record.get("metrics") or []:
                if metric.get("observation_id") in broken or not isinstance(metric.get("value"), (int, float)):
                    continue
                db.execute("INSERT OR IGNORE INTO observations VALUES (?,?,?,?,?,?)",
                           (subject, metric.get("metric_id"), metric.get("period_end"), float(metric["value"]),
                            metric.get("observation_id"), seen_at))

    def history(self, subject):
        with closing(self.connect()) as db:
            rows = db.execute("SELECT metric_id, period_end, value, observation_id FROM observations "
                              "WHERE subject=? ORDER BY metric_id, period_end", (subject,)).fetchall()
        series = {}
        for metric, period, value, observation in rows:
            series.setdefault(metric, []).append((period, value, observation))
        return series

    def raise_alert(self, alert_key, watchlist, rule_id, subject, receipt_id, seen_at):
        """True the first time this exact evidence fires this rule; False afterwards."""
        with closing(self.connect()) as db, db:
            cursor = db.execute("INSERT OR IGNORE INTO alerts VALUES (?,?,?,?,?,?)",
                                (alert_key, watchlist, rule_id, subject, receipt_id, seen_at))
            return cursor.rowcount == 1

    def save_receipt(self, receipt):
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO receipts VALUES (?,?,?,?)",
                       (receipt["receipt_id"], receipt["subject"].get("canonical_id") or receipt["subject"].get("review_slug"),
                        receipt["issued_at"], encode(receipt)))

    def receipt(self, receipt_id):
        with closing(self.connect()) as db:
            row = db.execute("SELECT body FROM receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def enqueue(self, message_id, alert_key, url, body: bytes, now):
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO outbox (message_id, alert_key, url, body, created_at, next_attempt_at) "
                       "VALUES (?,?,?,?,?,?)", (message_id, alert_key, url, body, now, now))

    def pending(self, now, limit=100):
        with closing(self.connect()) as db:
            return db.execute("SELECT message_id, url, body, attempts FROM outbox WHERE delivered_at IS NULL "
                              "AND attempts < ? AND next_attempt_at <= ? ORDER BY created_at LIMIT ?",
                              (MAX_ATTEMPTS, now, limit)).fetchall()

    def mark(self, message_id, *, now, delivered, error=None):
        with closing(self.connect()) as db, db:
            if delivered:
                db.execute("UPDATE outbox SET delivered_at=?, attempts=attempts+1, last_error=NULL WHERE message_id=?",
                           (now, message_id))
            else:
                attempts = db.execute("SELECT attempts FROM outbox WHERE message_id=?", (message_id,)).fetchone()[0] + 1
                db.execute("UPDATE outbox SET attempts=?, next_attempt_at=?, last_error=? WHERE message_id=?",
                           (attempts, now + min(2 ** attempts * 30, 21_600), (error or "")[:500], message_id))

    def outbox_counts(self):
        with closing(self.connect()) as db:
            delivered, waiting, failed = db.execute(
                "SELECT SUM(delivered_at IS NOT NULL), SUM(delivered_at IS NULL AND attempts < ?), "
                "SUM(delivered_at IS NULL AND attempts >= ?) FROM outbox", (MAX_ATTEMPTS, MAX_ATTEMPTS)).fetchone()
        return {"delivered": delivered or 0, "waiting": waiting or 0, "gave_up": failed or 0}


def alert_key(watchlist, result, subject):
    return digest({"watchlist": watchlist, "rule": result["rule_id"], "subject": subject,
                   "evidence": result["evidence"], "value": result["value"]})


# --- webhooks ----------------------------------------------------------------

def secret_bytes(secret: str) -> bytes:
    """Accept a Standard Webhooks ``whsec_`` secret or raw text of at least 24 bytes."""
    if secret.startswith("whsec_"):
        raw = base64.b64decode(secret[6:], validate=True)
    else:
        raw = secret.encode("utf-8")
    if len(raw) < 24:
        raise ValueError("webhook secret is too short")
    return raw


def sign_webhook(message_id: str, timestamp: int, body: bytes, secret: str) -> dict:
    signed = f"{message_id}.{timestamp}.".encode("utf-8") + body
    signature = base64.b64encode(hmac.new(secret_bytes(secret), signed, hashlib.sha256).digest()).decode("ascii")
    return {"webhook-id": message_id, "webhook-timestamp": str(timestamp), "webhook-signature": f"v1,{signature}"}


def verify_webhook(headers: dict, body: bytes, secret: str, *, now=None, tolerance=300) -> bool:
    """The receiver's check: signature over id.timestamp.body, inside a five-minute window."""
    lowered = {key.lower(): value for key, value in headers.items()}
    try:
        message_id, timestamp = lowered["webhook-id"], int(lowered["webhook-timestamp"])
        offered = [part.split(",", 1)[1] for part in lowered["webhook-signature"].split() if part.startswith("v1,")]
    except (KeyError, ValueError, IndexError):
        return False
    now = time.time() if now is None else now
    if abs(now - timestamp) > tolerance:
        return False
    expected = sign_webhook(message_id, timestamp, body, secret)["webhook-signature"].split(",", 1)[1]
    return any(hmac.compare_digest(expected, item) for item in offered)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def post(url, body: bytes, headers: dict, *, timeout=10):
    """POST once, with no redirects; True on any 2xx answer."""
    check_url(url)
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers=dict(headers, **{"Content-Type": "application/json",
                                                              "User-Agent": "FinancialEvidenceOverlay/1.0"}))
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(request, timeout=timeout) as response:
        return 200 <= response.status < 300


def deliver(state, secret: str, *, now=None, sender=post):
    """Send everything due in the outbox; failures back off and retry up to eight times."""
    now = time.time() if now is None else now
    results = []
    for message_id, url, body, _attempts in state.pending(now):
        headers = sign_webhook(message_id, int(now), body, secret)
        try:
            ok = bool(sender(url, body, headers))
            error = None if ok else "non-2xx answer"
        except Exception as exc:  # network failures are retried, never raised
            ok, error = False, f"{type(exc).__name__}: {exc}"
        state.mark(message_id, now=now, delivered=ok, error=error)
        results.append({"message_id": message_id, "delivered": ok, "error": error})
    return results


def secret_from_env(name):
    value = os.environ.get(name or "", "")
    if not value:
        raise ValueError(f"set {name} to the webhook signing secret")
    secret_bytes(value)
    return value
