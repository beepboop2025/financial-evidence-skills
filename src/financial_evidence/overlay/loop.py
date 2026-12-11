"""The overlay loop: fetch, resolve, check clocks and gaps, evaluate, sign, deliver.

One pass (``run_once``) does, for each institution on a watchlist:

1. read its public monitoring record (the end-of-day LiquiLens monitor);
2. confirm its canonical id, and that it matches the local snapshot;
3. check every metric's clocks (period end, publication, retrieval, availability
   and the run clock) and fail closed on any that break order;
4. keep the metric history locally and evaluate the public rules;
5. if a private book is attached, join its rows on the canonical id, check the
   book's own clocks and evaluate the private rules;
6. issue one fused receipt and queue a signed webhook for each rule that fired
   on evidence it has not fired on before.

The public data refreshes once a day, so a daily pass is the honest cadence.
Nothing in this loop sends the private book anywhere except the customer's own
webhook, and only when the watchlist asks for the full receipt.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
import os
from urllib.parse import quote
import urllib.request

from ..runtime.contracts import digest, encode
from . import AUTHORITY
from .adapters import join, row_digest
from .receipt import export_public, issue, new_salt
from .watch import (PRIVATE_RULES, SLUG, alert_key, deliver, evaluate_private, evaluate_public, gate,
                    load_watchlist, post)

RUN_SCHEMA = "liquilens.overlay-run.v1"
ALERT_SCHEMA = "liquilens.overlay-alert.v1"
DEFAULT_BASE = "https://api.liquilens.in/api/experimental/v1/banking/monitoring/institutions/"
MAX_BYTES = 2_097_152


def record_url(slug):
    base = os.environ.get("LIQUILENS_MONITOR_BASE", DEFAULT_BASE)
    if not base.startswith("https://") or not base.endswith("/"):
        raise ValueError("LIQUILENS_MONITOR_BASE must be an https URL ending in /")
    if not SLUG.match(slug):
        raise ValueError(f"not a review slug: {slug!r}")
    return base + quote(slug)


def fetch_record(slug, *, timeout=15):
    """Read one public monitoring record: fixed URL, bounded bytes, no redirects, no credentials."""
    url = record_url(slug)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    request = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "User-Agent": "FinancialEvidenceOverlay/1.0"})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=timeout) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("monitoring record exceeded its byte allowance")
    value = json.loads(raw)
    json.dumps(value, allow_nan=False)
    return value


# --- clocks ------------------------------------------------------------------

def _day(value):
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _moment(value):
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def public_checks(record, now: datetime):
    """Clock order per metric, plus coverage. Broken metrics are excluded from every rule."""
    broken, details = set(), []
    for metric in record.get("metrics") or []:
        period, published = _day(metric.get("period_end")), _day(metric.get("published_at"))
        retrieved, available = _moment(metric.get("retrieved_at")), _moment(metric.get("available_at"))
        problems = []
        if period is None or retrieved is None or available is None:
            problems.append("missing or unreadable clock")
        else:
            if retrieved.date() < period or available.date() < period:
                problems.append("evidence retrieved before its period ended")
            if published is not None and (published < period or published > retrieved.date()):
                problems.append("publication date outside period end and retrieval")
            if retrieved > now or available > now:
                problems.append("clock is later than this run")
        if problems:
            broken.add(metric.get("observation_id"))
            details.append({"observation_id": metric.get("observation_id"), "metric_id": metric.get("metric_id"),
                            "problems": problems})
    gaps = record.get("gaps") or []
    checks = [
        {"id": "public.clock_order", "state": "fail" if details else "pass", "detail": details},
        {"id": "public.coverage", "state": "partial" if gaps or not record.get("coverage_complete") else "complete",
         "detail": {"gaps": len(gaps), "not_collected": sum(1 for gap in gaps if gap.get("collection") == "not_collected")}},
        {"id": "public.authority", "state": "pass" if record.get("score_authority") is False
         and record.get("human_review_required") is True else "fail",
         "detail": "served record keeps score authority off and human review on"},
    ]
    return checks, broken


def private_checks(rows, now: datetime, max_age_days):
    if not rows:
        return [], False
    days = sorted(date.fromisoformat(row["book_as_of"]) for row in rows)
    future = days[-1] > now.date()
    age = (now.date() - days[0]).days
    stale = max_age_days is not None and age > max_age_days
    checks = [
        {"id": "private.clock_order", "state": "fail" if future else "pass",
         "detail": "book dated after this run" if future else "book_as_of is not after the run"},
        {"id": "private.book_age", "state": "fail" if stale else "pass",
         "detail": {"oldest_book_as_of": days[0].isoformat(), "age_days": age, "max_age_days": max_age_days}},
    ]
    return checks, future or stale


# --- partitions --------------------------------------------------------------

def public_partition(record, slug, checks, results):
    access = record.get("access") or {}
    return {
        "source": {"url": record_url(slug), "schema": record.get("schema"),
                   "policy_version": record.get("policy_version"), "as_of": record.get("as_of"),
                   "public_review_sha256": record.get("public_review_sha256"),
                   "access_tier": access.get("tier")},
        "rights": {"scope": "public_research",
                   "terms": "The LiquiLens terms for the serving access tier apply to these values.",
                   "withheld": [item.get("depth") for item in access.get("withheld") or []]},
        "status": record.get("status"), "priority": record.get("priority"),
        "latest_period": record.get("latest_period"),
        "observations": [{name: metric.get(name) for name in (
            "metric_id", "value", "unit", "period_end", "published_at", "retrieved_at", "available_at",
            "status", "observation_id", "fact_id")} | {
            "source_document_sha256": sorted({doc.get("sha256") for doc in metric.get("source_documents") or []
                                               if doc.get("sha256")})} for metric in record.get("metrics") or []],
        "served_warnings": [{name: item.get(name) for name in ("kind", "alert_id", "rule", "observation_id")}
                            for item in record.get("warnings") or []],
        "gaps": [{name: gap.get(name) for name in ("category", "field", "collection")}
                 for gap in record.get("gaps") or []],
        "validation": record.get("validation"),
        "checks": checks,
        "rules": results,
    }


def run_once(watchlist, *, state, key: bytes, key_id: str, snapshot=None, book=None,
             fetch=fetch_record, now=None, secret=None, sender=post):
    """One pass over a watchlist. ``book`` is a list of attachment rows from ``adapters.normalize``."""
    watchlist = load_watchlist(watchlist)
    now = now or datetime.now(timezone.utc)
    stamp = now.isoformat().replace("+00:00", "Z")
    public_rules = [rule for rule in watchlist["rules"] if rule["type"] not in PRIVATE_RULES]
    private_rules = [rule for rule in watchlist["rules"] if rule["type"] in PRIVATE_RULES]
    limits = watchlist.get("limits", {})
    delivery = watchlist.get("delivery")

    joined, queue = ([], [])
    if book:
        if snapshot is None:
            raise ValueError("a private book needs an ontology snapshot to join on")
        joined, queue = join(book, snapshot)
        for row in joined:
            row["local_key"] = digest({name: row[name] for name in ("book", "row_id", "measures", "book_as_of")})

    subjects, enqueued = [], 0
    for item in watchlist["institutions"]:
        requested_id = item if ":" in item else None
        slug = item if requested_id is None else (snapshot.review_slug(item) if snapshot else None)
        if not slug:
            subjects.append({"institution": item, "status": "unresolved",
                             "detail": "canonical id has no review slug in the snapshot"})
            continue
        try:
            record = fetch(slug)
        except Exception as exc:  # one unreachable record never stops the pass
            subjects.append({"institution": item, "slug": slug, "status": "unavailable",
                             "detail": f"{type(exc).__name__}: {exc}"[:300]})
            continue
        if record.get("status") == "not_covered" or "metrics" not in record:
            subjects.append({"institution": item, "slug": slug, "status": record.get("status", "unreadable"),
                             "detail": "not covered by the public monitor; absence is not calm"})
            continue
        canonical = record.get("ontology_id")
        identity = []
        if requested_id and canonical != requested_id:
            identity.append(f"record is for {canonical}, not {requested_id}")
        if snapshot is not None and canonical:
            entity = snapshot.get(canonical)
            if entity is None:
                identity.append("served canonical id is not in the local snapshot")
            elif entity.keys.get("review_slug") not in (None, slug):
                identity.append("snapshot review slug differs from the served slug")
        checks, broken = public_checks(record, now)
        checks.insert(0, {"id": "identity", "state": "fail" if identity else "pass", "detail": identity})
        subject = {"canonical_id": canonical, "review_slug": slug, "name": record.get("name")}
        if identity:
            results = [{"rule_id": rule["id"], "type": rule["type"], "state": "unknown",
                        "reason": "identity check failed", "evidence": [], "value": None} for rule in public_rules]
        else:
            state.remember(canonical, record, stamp, broken)
            history = state.history(canonical)
            results = gate(public_rules, [evaluate_public(rule, record, {"broken_observations": broken}, history)
                                          for rule in public_rules])
        public = public_partition(record, slug, checks, [r for r in results if r["type"] not in PRIVATE_RULES])

        private = None
        rows = [row for row in joined if row["canonical_id"] == canonical] if not identity else []
        if book and private_rules:
            fired_public = {r["rule_id"] for r in results if r["state"] == "fired"}
            book_checks, blocked = private_checks(rows, now, limits.get("max_book_age_days", 7))
            private_results = []
            for rule in private_rules:
                if identity or blocked:
                    private_results.append({"rule_id": rule["id"], "type": rule["type"], "state": "unknown",
                                            "reason": "identity or book clock check failed", "evidence": [], "value": None})
                else:
                    private_results.append(evaluate_private(rule, rows, fired_public))
            salt = new_salt()
            salt_rows = [{"row_id": row["row_id"], "book_as_of": row["book_as_of"],
                          "resolution_step": row["resolution_step"],
                          "row_sha256": row_digest({k: row[k] for k in ("row_id", "identifiers", "measures",
                                                                        "dimensions", "book_as_of")}, salt)}
                         for row in rows]
            measures = sorted({name for row in rows for name in row["measures"]})
            private = {
                "book": rows[0]["book"] if rows else book[0]["book"],
                "clocks": {"book_as_of_min": min((r["book_as_of"] for r in rows), default=None),
                           "book_as_of_max": max((r["book_as_of"] for r in rows), default=None),
                           "extracted_at": stamp},
                "rows": salt_rows,
                "aggregates": {name: (None if any(r["measures"].get(name) is None for r in rows)
                                      else sum(r["measures"][name] for r in rows)) for name in measures},
                "join": {"ontology_snapshot_sha256": snapshot.sha256, "snapshot_source": snapshot.source},
                "checks": book_checks,
                "rules": private_results,
                "salt": salt,
            }
            results = results + private_results
        elif private_rules:
            results = results + [{"rule_id": rule["id"], "type": rule["type"], "state": "unknown",
                                  "reason": "no private book attached to this pass", "evidence": [], "value": None}
                                 for rule in private_rules]

        receipt = issue(subject=subject, public=public, private=private, issued_at=stamp, key=key, key_id=key_id)
        state.save_receipt(receipt)

        fired = [r for r in results if r["state"] == "fired"]
        new = []
        for result in fired:
            akey = alert_key(watchlist["name"], result, canonical)
            if state.raise_alert(akey, watchlist["name"], result["rule_id"], canonical, receipt["receipt_id"], stamp):
                new.append(result["rule_id"])
                if delivery:
                    body = alert_body(watchlist, subject, result, receipt, stamp, delivery.get("receipt_scope", "public"))
                    state.enqueue("msg_" + akey[:32], akey, delivery["url"], body, now.timestamp())
                    enqueued += 1
        subjects.append({"institution": item, "slug": slug, "canonical_id": canonical, "status": record.get("status"),
                         "receipt_id": receipt["receipt_id"], "fired": [r["rule_id"] for r in fired], "new_alerts": new,
                         "unknown": [r["rule_id"] for r in results if r["state"] == "unknown"],
                         "private_rows": len(rows)})

    deliveries = deliver(state, secret, now=now.timestamp(), sender=sender) if (delivery and secret) else []
    return {"schema": RUN_SCHEMA, "watchlist": watchlist["name"], "ran_at": stamp, "subjects": subjects,
            "review_queue": queue, "webhooks_queued": enqueued, "deliveries": deliveries,
            "outbox": state.outbox_counts(), "authority": dict(AUTHORITY)}


def alert_body(watchlist, subject, result, receipt, stamp, scope):
    rule = dict(result)
    if scope == "public" and result["type"] in PRIVATE_RULES:
        rule.update(evidence=[], value=None, reason="a private-book rule fired; open the full receipt locally")
    return encode({"type": ALERT_SCHEMA, "watchlist": watchlist["name"], "fired_at": stamp, "subject": subject,
                   "rule": rule, "receipt_id": receipt["receipt_id"],
                   "receipt": receipt if scope == "full" else export_public(receipt),
                   "authority": dict(AUTHORITY)})
