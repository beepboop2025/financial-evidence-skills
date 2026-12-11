"""Customer-side overlay: ontology join, adapters, receipts, rules, webhooks and the loop.

All institutions, keys and values here are synthetic. No test touches the network.
"""

import copy
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from financial_evidence.overlay import AUTHORITY
from financial_evidence.overlay.adapters import join, normalize, read_json, read_source, read_sqlite
from financial_evidence.overlay.cli import main
from financial_evidence.overlay.loop import public_checks, run_once
from financial_evidence.overlay.ontology import Snapshot, normalize_name
from financial_evidence.overlay.receipt import export_public, issue, verify
from financial_evidence.overlay.watch import (State, evaluate_private, evaluate_public, load_watchlist,
                                              sign_webhook, verify_webhook)

KEY = b"k" * 32
SECRET = "test-webhook-secret-0123456789"
NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)

OBJECTS = [
    {"id": "inst:in/rbi/example-bank-limited", "kind": "inst", "label": "Example Bank Limited",
     "legal_name": "Example Bank Limited", "keys": {"review_slug": "example-bank", "lei": "5493001EXAMPLE000001"},
     "aliases": ["EBL"]},
    {"id": "inst:in/rbi/sample-co-operative-bank-ltd", "kind": "inst", "label": "The Sample Co-operative Bank Ltd",
     "keys": {"review_slug": "sample-coop-bank", "cin": "U65100MH2000PTC000001"}},
    {"id": "inst:in/rbi/twin-finance-a", "kind": "inst", "label": "Twin Finance (A)", "legal_name": "Twin Finance Ltd",
     "keys": {}},
    {"id": "inst:in/rbi/twin-finance-b", "kind": "inst", "label": "Twin Finance (B)", "legal_name": "Twin Finance Limited",
     "keys": {}},
]


def snapshot():
    return Snapshot(OBJECTS, source="synthetic")


def metric(metric_id, value, *, period="2026-09-30", status="current", observation=None, age=72,
           retrieved="2026-12-04T12:00:00+00:00", available="2026-12-04T18:00:00+00:00"):
    return {"metric_id": metric_id, "value": value, "unit": "percent", "period_end": period,
            "published_at": "2026-10-17", "retrieved_at": retrieved, "available_at": available,
            "status": status, "age_days": age, "observation_id": observation or f"obs-{metric_id}-{period}",
            "fact_id": f"fact-{metric_id}-{period}",
            "source_documents": [{"url": "issuer's own published filing", "sha256": "a" * 64}]}


def record(slug="example-bank", gnpa=1.2, *, period="2026-09-30", warnings=(), status="insufficient_visibility",
           ontology_id="inst:in/rbi/example-bank-limited", **metric_args):
    return {"schema": "liquilens.institution-monitoring.v1", "policy_version": "liquilens.institution-monitoring-policy.v2",
            "as_of": "2026-12-11", "slug": slug, "name": "Example Bank Limited", "ontology_id": ontology_id,
            "status": status, "priority": "evidence_review", "latest_period": period,
            "metrics": [metric("gnpa_pct", gnpa, period=period, **metric_args),
                        metric("crar_pct", 16.5, period=period)],
            "categories": [{"id": "refinancing", "status": "insufficient_visibility"},
                           {"id": "capital", "status": "partial"}],
            "gaps": [{"category": "governance", "field": "regulatory_actions", "collection": "not_collected"}],
            "warnings": list(warnings), "coverage_complete": False,
            "validation": {"historical_prediction_validated": False},
            "score_authority": False, "human_review_required": True, "public_review_sha256": "b" * 64,
            "access": {"tier": "anonymous", "withheld": [{"depth": "provenance"}]}}


def watchlist(**changes):
    value = {"schema": "liquilens.watchlist.v1", "name": "treasury-counterparties",
             "institutions": ["example-bank", "missing-bank"],
             "rules": [{"id": "gnpa-high", "type": "threshold", "metric": "gnpa_pct", "op": ">=", "value": 3.0},
                       {"id": "gnpa-jump", "type": "change", "metric": "gnpa_pct", "op": ">=", "value": 0.5},
                       {"id": "served-warning", "type": "warning", "kind": "deterioration"},
                       {"id": "stale", "type": "staleness"},
                       {"id": "exposure-at-risk", "type": "exposure", "measure": "exposure_inr_crore", "op": ">=",
                        "value": 100, "requires": ["gnpa-high", "gnpa-jump", "served-warning"]}],
             "limits": {"max_book_age_days": 7},
             "delivery": {"url": "https://hooks.example.internal/liquilens", "secret_env": "TEST_SECRET",
                          "key_id": "k1"}}
    value.update(changes)
    return value


MAPPING = {"schema": "liquilens.attachment-mapping.v1", "book": "treasury-placements", "row_id": "Deal",
           "identifiers": {"canonical_id": "LiquiLens ID", "lei": "LEI", "name": "Counterparty"},
           "measures": {"exposure_inr_crore": "Exposure (INR cr)"}, "dimensions": {"desk": "Desk"},
           "book_as_of": "2026-12-10"}


def book_rows():
    rows = [{"Deal": "D-1", "LiquiLens ID": "", "LEI": "5493001EXAMPLE000001", "Counterparty": "Example Bank",
             "Exposure (INR cr)": "80", "Desk": "treasury"},
            {"Deal": "D-2", "LiquiLens ID": "inst:in/rbi/example-bank-limited", "LEI": "", "Counterparty": "",
             "Exposure (INR cr)": "45.5", "Desk": "treasury"},
            {"Deal": "D-3", "LiquiLens ID": "", "LEI": "", "Counterparty": "Twin Finance",
             "Exposure (INR cr)": "10", "Desk": "co-lending"}]
    accepted, rejected = normalize(rows, MAPPING)
    assert not rejected
    return accepted


class OntologyTests(unittest.TestCase):
    def test_resolution_order_and_normalization(self):
        snap = snapshot()
        self.assertEqual(snap.resolve("inst:in/rbi/example-bank-limited")["step"], "canonical_id")
        self.assertEqual(snap.resolve("5493001example000001")["step"], "key:lei")
        self.assertEqual(snap.resolve("example-bank")["id"], "inst:in/rbi/example-bank-limited")
        self.assertEqual(snap.resolve("ebl")["step"], "label_or_alias")
        coop = snap.resolve("sample cooperative bank")
        self.assertEqual((coop["status"], coop["step"]), ("resolved", "legal_name"))
        self.assertEqual(normalize_name("The Sample Co-op Bank Pvt. Ltd."), "sample cooperative bank")

    def test_ambiguity_is_never_guessed(self):
        result = snapshot().resolve("Twin Finance")
        self.assertEqual(result["status"], "ambiguous")
        self.assertEqual(len(result["candidates"]), 2)
        self.assertEqual(snapshot().resolve("inst:in/rbi/nope")["status"], "not_found")
        self.assertEqual(snapshot().resolve("Bajaj Fin")["status"], "not_found")

    def test_identifiers_must_agree(self):
        snap = snapshot()
        agree = snap.resolve_identifiers({"lei": "5493001EXAMPLE000001", "name": "Example Bank Limited"})
        self.assertEqual(agree["id"], "inst:in/rbi/example-bank-limited")
        clash = snap.resolve_identifiers({"lei": "5493001EXAMPLE000001", "cin": "U65100MH2000PTC000001"})
        self.assertEqual(clash["status"], "conflict")

    def test_snapshot_rejects_bad_objects_and_loads_csv(self):
        with self.assertRaises(ValueError):
            Snapshot([{"id": "bank:in/x", "label": "X"}])
        with self.assertRaises(ValueError):
            Snapshot([OBJECTS[0], OBJECTS[0]])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "snapshot.csv"
            path.write_text("id,label,legal_name,aliases,key_review_slug,key_lei\n"
                            "inst:in/rbi/example-bank-limited,Example Bank Limited,,EBL,example-bank,"
                            "5493001EXAMPLE000001\n", encoding="utf-8")
            snap = Snapshot.load(path)
        self.assertEqual(snap.review_slug("inst:in/rbi/example-bank-limited"), "example-bank")
        self.assertEqual(len(snap.sha256), 64)


class AdapterTests(unittest.TestCase):
    def test_measures_blank_is_missing_and_duplicates_are_rejected(self):
        rows = [{"Deal": "A", "LEI": "x", "Exposure (INR cr)": "1,200.5"},
                {"Deal": "B", "LEI": "x", "Exposure (INR cr)": "(30)"},
                {"Deal": "C", "LEI": "x", "Exposure (INR cr)": ""},
                {"Deal": "C", "LEI": "x", "Exposure (INR cr)": "1"},
                {"Deal": "D", "Exposure (INR cr)": "1"},
                {"Deal": "E", "LEI": "x", "Exposure (INR cr)": "nan"}]
        accepted, rejected = normalize(rows, MAPPING)
        self.assertEqual([row["measures"]["exposure_inr_crore"] for row in accepted], [1200.5, -30.0, None])
        self.assertEqual(len(rejected), 3)

    def test_mapping_is_strict(self):
        for broken in ({"schema": "x"}, dict(MAPPING, extra=1), dict(MAPPING, identifiers={"isin": "ISIN"}),
                       dict(MAPPING, book_as_of_column="AsOf")):
            with self.assertRaises(ValueError):
                normalize([], broken)

    def test_join_sends_unclear_rows_to_review(self):
        joined, queue = join(book_rows(), snapshot())
        self.assertEqual({row["row_id"] for row in joined}, {"D-1", "D-2"})
        self.assertEqual(queue[0]["status"], "ambiguous")

    def test_sqlite_is_read_only_and_odata_body_is_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "book.sqlite"
            with sqlite3.connect(db) as connection:
                connection.execute("CREATE TABLE deals (Deal TEXT, LEI TEXT)")
                connection.execute("INSERT INTO deals VALUES ('A', 'x')")
            connection.close()
            self.assertEqual(read_source(db, query="SELECT * FROM deals"), [{"Deal": "A", "LEI": "x"}])
            with self.assertRaises(ValueError):
                read_sqlite(db, "DELETE FROM deals")
            with self.assertRaises(sqlite3.OperationalError):
                read_sqlite(db, "WITH x AS (SELECT 1) INSERT INTO deals VALUES ('B','y')")
            body = Path(folder) / "odata.json"
            body.write_text(json.dumps({"@odata.context": "x", "value": [{"Deal": "A"}]}), encoding="utf-8")
            self.assertEqual(read_json(body), [{"Deal": "A"}])


class ReceiptTests(unittest.TestCase):
    def make(self):
        return issue(subject={"canonical_id": "inst:in/rbi/example-bank-limited"},
                     public={"observations": [{"metric_id": "gnpa_pct", "value": 1.2}]},
                     private={"rows": [{"row_id": "D-1"}], "aggregates": {"exposure": 80.0}},
                     issued_at="2026-12-11T12:00:00Z", key=KEY, key_id="k1")

    def test_issue_and_verify(self):
        receipt = self.make()
        self.assertEqual(verify(receipt, KEY), [])
        self.assertEqual(receipt["authority"], AUTHORITY)
        self.assertEqual(receipt["partitions"]["private"]["rights"]["scope"], "internal_only")
        self.assertTrue(verify(receipt, b"z" * 32))

    def test_tampering_is_detected(self):
        for path in (("public", "observations"), ("private", "aggregates")):
            receipt = self.make()
            receipt["partitions"][path[0]][path[1]] = "edited"
            self.assertTrue(verify(receipt, KEY))
        receipt = self.make()
        receipt["authority"] = dict(AUTHORITY, score_authority=True)
        self.assertTrue(verify(receipt, KEY))

    def test_public_export_withholds_the_book_and_still_verifies(self):
        receipt = self.make()
        view = export_public(receipt)
        self.assertNotIn("private", view["partitions"])
        self.assertNotIn("D-1", json.dumps(view))
        self.assertEqual(view["private_partition"], "withheld")
        self.assertEqual(verify(view, KEY), [])
        self.assertNotEqual(self.make()["manifest"]["private_sha256"], receipt["manifest"]["private_sha256"])

    def test_short_keys_are_refused(self):
        with self.assertRaises(ValueError):
            issue(subject={}, public={}, issued_at="x", key=b"short", key_id="k")


class RuleTests(unittest.TestCase):
    rule = {"id": "gnpa-high", "type": "threshold", "metric": "gnpa_pct", "op": ">=", "value": 3.0}

    def test_threshold_states(self):
        self.assertEqual(evaluate_public(self.rule, record(gnpa=3.4), {}, {})["state"], "fired")
        self.assertEqual(evaluate_public(self.rule, record(gnpa=1.0), {}, {})["state"], "not_fired")
        overdue = record(gnpa=9.0)
        overdue["metrics"][0]["status"] = "overdue"
        self.assertEqual(evaluate_public(self.rule, overdue, {}, {})["state"], "unknown")
        broken = evaluate_public(self.rule, record(gnpa=9.0), {"broken_observations": {"obs-gnpa_pct-2026-09-30"}}, {})
        self.assertEqual(broken["state"], "unknown")

    def test_change_needs_two_periods(self):
        rule = {"id": "jump", "type": "change", "metric": "gnpa_pct", "op": ">=", "value": 0.5}
        self.assertEqual(evaluate_public(rule, record(), {}, {"gnpa_pct": [("2026-09-30", 1.0, "o1")]})["state"], "unknown")
        history = {"gnpa_pct": [("2026-06-30", 1.0, "o0"), ("2026-09-30", 1.7, "o1")]}
        result = evaluate_public(rule, record(), {}, history)
        self.assertEqual((result["state"], result["value"]), ("fired", 0.7))

    def test_warning_gap_status_and_staleness(self):
        served = record(warnings=[{"kind": "deterioration", "alert_id": "alert-1"}])
        self.assertEqual(evaluate_public({"id": "w", "type": "warning", "kind": "deterioration"}, served, {}, {})["evidence"],
                         ["alert-1"])
        self.assertEqual(evaluate_public({"id": "g", "type": "gap", "category": "refinancing"}, record(), {}, {})["state"],
                         "fired")
        self.assertEqual(evaluate_public({"id": "s", "type": "status", "statuses": ["deterioration"]}, record(), {}, {})["state"],
                         "not_fired")
        empty = record()
        empty["metrics"] = []
        self.assertEqual(evaluate_public({"id": "st", "type": "staleness"}, empty, {}, {})["state"], "fired")

    def test_sequential_change_reports_missing_history(self):
        rule = {"id": "seq", "type": "sequential_change", "metric": "gnpa_pct"}
        self.assertEqual(evaluate_public(rule, record(), {}, {"gnpa_pct": [("p", 1.0, "o")]})["state"], "unknown")

    def test_exposure_respects_requires_and_missing_values(self):
        rule = watchlist()["rules"][-1]
        rows = [{"measures": {"exposure_inr_crore": 80.0}, "local_key": "a"},
                {"measures": {"exposure_inr_crore": 45.5}, "local_key": "b"}]
        self.assertEqual(evaluate_private(rule, rows, set())["state"], "not_fired")
        self.assertEqual(evaluate_private(rule, rows, {"gnpa-high"})["value"], 125.5)
        rows[1]["measures"]["exposure_inr_crore"] = None
        self.assertEqual(evaluate_private(rule, rows, {"gnpa-high"})["state"], "unknown")

    def test_watchlist_validation(self):
        load_watchlist(watchlist())
        broken = [watchlist(extra=1), watchlist(institutions=[]), watchlist(institutions=["Bad Slug"]),
                  watchlist(rules=[{"id": "x", "type": "magic"}]),
                  watchlist(rules=[{"id": "x", "type": "threshold", "metric": "m", "op": "==", "value": 1}]),
                  watchlist(rules=[{"id": "x", "type": "warning", "kind": "k", "requires": ["y"]}]),
                  watchlist(delivery={"url": "http://hooks.example.com/x"})]
        for value in broken:
            with self.assertRaises(ValueError):
                load_watchlist(value)
        load_watchlist(watchlist(delivery={"url": "http://127.0.0.1:8080/hook"}))


class WebhookTests(unittest.TestCase):
    def test_standard_webhooks_round_trip(self):
        body = b'{"a":1}'
        headers = sign_webhook("msg_1", 1_700_000_000, body, SECRET)
        self.assertTrue(headers["webhook-signature"].startswith("v1,"))
        self.assertTrue(verify_webhook(headers, body, SECRET, now=1_700_000_010))
        self.assertFalse(verify_webhook(headers, b'{"a":2}', SECRET, now=1_700_000_010))
        self.assertFalse(verify_webhook(headers, body, SECRET, now=1_700_001_000))
        self.assertFalse(verify_webhook({}, body, SECRET))
        import base64
        whsec = "whsec_" + base64.b64encode(b"x" * 32).decode()
        signed = sign_webhook("msg_2", 10, body, whsec)
        self.assertTrue(verify_webhook(signed, body, whsec, now=10))


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.state = State(Path(self.folder.name) / "state.sqlite")
        self.records = {"example-bank": record(gnpa=3.4, warnings=[{"kind": "deterioration", "alert_id": "alert-1"}]),
                        "missing-bank": {"schema": "liquilens.institution-monitoring.v1", "status": "not_covered"}}
        self.sent = []

    def tearDown(self):
        self.folder.cleanup()

    def fetch(self, slug):
        return copy.deepcopy(self.records[slug])

    def sender(self, url, body, headers):
        self.sent.append((url, body, headers))
        return True

    def run_pass(self, now=NOW, **changes):
        args = dict(state=self.state, key=KEY, key_id="k1", snapshot=snapshot(), book=book_rows(),
                    fetch=self.fetch, now=now, secret=SECRET, sender=self.sender)
        args.update(changes)
        return run_once(watchlist(), **args)

    def test_first_pass_alerts_and_second_pass_is_quiet(self):
        first = self.run_pass()
        bank, missing = first["subjects"]
        self.assertEqual(missing["status"], "not_covered")
        self.assertEqual(set(bank["new_alerts"]), {"gnpa-high", "served-warning", "exposure-at-risk"})
        self.assertIn("gnpa-jump", bank["unknown"])
        self.assertEqual(bank["private_rows"], 2)
        self.assertEqual(first["review_queue"][0]["row_id"], "D-3")
        self.assertEqual(len(self.sent), 3)
        _url, body, headers = self.sent[0]
        self.assertTrue(verify_webhook(headers, body, SECRET, now=NOW.timestamp()))
        second = self.run_pass(now=NOW + timedelta(days=1))
        self.assertEqual(second["subjects"][0]["new_alerts"], [])
        self.assertEqual(len(self.sent), 3)

    def test_public_scope_webhooks_never_carry_the_book(self):
        self.run_pass()
        for _url, body, _headers in self.sent:
            text = body.decode()
            for private in ("D-1", "D-2", "125.5", "treasury-placements", "5493001EXAMPLE000001"):
                self.assertNotIn(private, text)
        receipt = self.state.receipt(self.run_pass()["subjects"][0]["receipt_id"])
        self.assertEqual(verify(receipt, KEY), [])
        self.assertEqual(receipt["partitions"]["private"]["aggregates"]["exposure_inr_crore"], 125.5)
        self.assertEqual(len(receipt["partitions"]["private"]["rows"][0]["row_sha256"]), 64)

    def test_new_period_fires_the_change_rule(self):
        self.records["example-bank"] = record(gnpa=1.0, period="2026-06-30", observation="obs-old")
        self.run_pass(book=None)
        self.records["example-bank"] = record(gnpa=1.8)
        result = self.run_pass(now=NOW + timedelta(days=1), book=None)
        self.assertIn("gnpa-jump", result["subjects"][0]["new_alerts"])

    def test_broken_clocks_fail_closed(self):
        self.records["example-bank"] = record(gnpa=9.0, retrieved="2026-09-01T00:00:00+00:00")
        result = self.run_pass(book=None)
        self.assertIn("gnpa-high", result["subjects"][0]["unknown"])
        checks, broken = public_checks(record(available="2027-01-01T00:00:00+00:00"), NOW)
        self.assertEqual(checks[0]["state"], "fail")
        self.assertTrue(broken)

    def test_identity_mismatch_makes_everything_unknown(self):
        self.records["example-bank"] = record(gnpa=9.0, ontology_id="inst:in/rbi/sample-co-operative-bank-ltd")
        subject = self.run_pass()["subjects"][0]
        self.assertEqual(subject["fired"], [])
        self.assertEqual(len(subject["unknown"]), 5)

    def test_stale_book_blocks_private_rules(self):
        rows = book_rows()
        for row in rows:
            row["book_as_of"] = "2026-11-01"
        subject = self.run_pass(book=rows)["subjects"][0]
        self.assertIn("exposure-at-risk", subject["unknown"])

    def test_unreachable_records_and_failed_delivery_are_kept(self):
        def broken_fetch(slug):
            raise ConnectionError("offline")
        result = self.run_pass(fetch=broken_fetch)
        self.assertEqual({s["status"] for s in result["subjects"]}, {"unavailable"})
        failing = self.run_pass(sender=lambda *a: False)
        self.assertEqual(failing["outbox"]["waiting"], 3)
        self.assertEqual(self.state.pending(NOW.timestamp()), [])

    def test_canonical_ids_on_the_watchlist_use_the_snapshot_slug(self):
        value = watchlist(institutions=["inst:in/rbi/example-bank-limited", "inst:in/rbi/twin-finance-a"])
        result = run_once(value, state=self.state, key=KEY, key_id="k1", snapshot=snapshot(), fetch=self.fetch, now=NOW)
        self.assertEqual(result["subjects"][0]["slug"], "example-bank")
        self.assertEqual(result["subjects"][1]["status"], "unresolved")


class CliTests(unittest.TestCase):
    def test_attach_resolve_and_receipt_commands(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "snapshot.json").write_text(json.dumps({"schema": "liquilens.ontology-snapshot.v1",
                                                              "objects": OBJECTS}), encoding="utf-8")
            (folder / "mapping.json").write_text(json.dumps(MAPPING), encoding="utf-8")
            (folder / "book.csv").write_text("Deal,LiquiLens ID,LEI,Counterparty,Exposure (INR cr),Desk\n"
                                             "D-1,,5493001EXAMPLE000001,,80,treasury\n"
                                             "D-3,,,Twin Finance,10,co-lending\n", encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["attach", "--snapshot", str(folder / "snapshot.json"), "--mapping",
                             str(folder / "mapping.json"), "--input", str(folder / "book.csv"),
                             "--out", str(folder / "out")])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.getvalue())["review_queue"], 1)
            self.assertIn("ambiguous", (folder / "out" / "review_queue.csv").read_text())
            out = io.StringIO()
            with redirect_stdout(out):
                main(["resolve", "--snapshot", str(folder / "snapshot.json"), "EBL"])
            self.assertEqual(json.loads(out.getvalue())["results"][0]["status"], "resolved")
            receipt = ReceiptTests().make()
            (folder / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
            with patch.dict(os.environ, {"LIQUILENS_RECEIPT_KEY": KEY.decode()}), redirect_stdout(io.StringIO()):
                self.assertEqual(main(["receipt", "verify", str(folder / "receipt.json")]), 0)
            receipt["partitions"]["public"]["observations"] = []
            (folder / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
            with patch.dict(os.environ, {"LIQUILENS_RECEIPT_KEY": KEY.decode()}), redirect_stdout(io.StringIO()):
                self.assertEqual(main(["receipt", "verify", str(folder / "receipt.json")]), 1)


if __name__ == "__main__":
    unittest.main()
