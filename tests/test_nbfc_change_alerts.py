"""NBFC change alerts: the quarterly preset, seeded comparatives and comparable history.

SYNTHETIC TEST DATA ONLY. "Example NBFC" is not a real institution, every value
below is made up for these tests, and every source URL uses the reserved
.invalid domain. No test touches the network.
"""

import copy
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from financial_evidence.overlay.cli import main
from financial_evidence.overlay.comparatives import (REDACTED_URL, ComparableState, previous_quarter_end,
                                                     run_preset, seed_comparatives)
from financial_evidence.overlay.ontology import Snapshot
from financial_evidence.overlay.presets import load_preset, render
from financial_evidence.overlay.receipt import verify
from financial_evidence.overlay.watch import verify_webhook

KEY = b"k" * 32
SECRET = "test-webhook-secret-0123456789"
HOOK = "https://hooks.example.invalid/nbfc"
NOW = datetime(2026, 12, 12, 6, tzinfo=timezone.utc)
SLUG = "example-nbfc"
CANONICAL = "inst:in/rbi/example-nbfc-limited"
SERIES = load_preset("nbfc_quarterly")["series"]

# Synthetic prior quarter (2026-06-30) and current quarter (2026-09-30). Expected outcomes with the
# preset defaults: CRAR falls 2.5 points (fires), GNPA rises 0.6 (fires), gross Stage 3 rises 0.35
# (does not fire), LCR falls 20 (does not fire); CRAR 21.5 and LCR 170 sit above their floors.
PRIOR = {"crar_pct_standalone": 24.0, "gnpa_pct_standalone": 1.2, "gross_stage3_pct_standalone": 1.25,
         "lcr_pct_standalone": 190.0}
CURRENT = {"crar_pct_standalone": 21.5, "gnpa_pct_standalone": 1.8, "gross_stage3_pct_standalone": 1.6,
           "lcr_pct_standalone": 170.0}
CONCEPTS = {"crar_pct_standalone": "crar", "gnpa_pct_standalone": "gnpa",
            "gross_stage3_pct_standalone": "gross_stage3", "lcr_pct_standalone": "lcr"}


def served_metric(metric_id, value, *, period="2026-09-30", unit="percent", scope="standalone", status="current"):
    return {"metric_id": metric_id, "concept": CONCEPTS.get(metric_id, "other"), "value": value, "unit": unit,
            "scope": scope, "period_end": period, "published_at": "2026-11-12",
            "retrieved_at": "2026-11-30T04:00:00+00:00", "available_at": "2026-11-30T04:00:00+00:00",
            "status": status, "observation_id": f"obs-{metric_id}-{period}-{value}",
            "fact_id": f"fact-{metric_id}-{period}",
            "change": {"status": "unavailable", "reason": "No comparable reviewed prior reporting period"},
            "source_documents": [{"url": "issuer's own published filing", "sha256": "c" * 64}]}


def served_record(values=None, *, period="2026-09-30", slug=SLUG, ontology_id=CANONICAL, **metric_args):
    values = CURRENT if values is None else values
    return {"schema": "liquilens.institution-monitoring.v1",
            "policy_version": "liquilens.institution-monitoring-policy.v2", "as_of": "2026-12-12",
            "slug": slug, "name": "Example NBFC Limited (synthetic)", "institution_type": "nbfc",
            "ontology_id": ontology_id, "status": "insufficient_visibility", "priority": "evidence_review",
            "latest_period": period,
            "metrics": [served_metric(metric_id, value, period=period, **metric_args)
                        for metric_id, value in values.items()],
            "categories": [], "gaps": [], "warnings": [], "coverage_complete": False,
            "validation": {"historical_prediction_validated": False}, "score_authority": False,
            "human_review_required": True, "public_review_sha256": "b" * 64,
            "access": {"tier": "anonymous", "withheld": [{"depth": "monitoring.history"}]}}


def seed(metric, value, *, entity=SLUG, period="2026-06-30", unit="percent", scope="standalone",
         retrieved="2026-11-20T09:00:00Z"):
    return {"entity": entity, "metric": metric, "period_end": period, "value": value, "unit": unit,
            "statement_scope": scope,
            "source": {"url": "https://filings.example.invalid/synthetic-test-data/q1-fy27.pdf",
                       "sha256": hashlib.sha256(b"synthetic test filing").hexdigest(), "retrieved_utc": retrieved}}


def prior_records(entity=SLUG, period="2026-06-30"):
    names = {"crar_pct_standalone": "crar_pct", "gnpa_pct_standalone": "gnpa",
             "gross_stage3_pct_standalone": "gross_stage3_pct_standalone", "lcr_pct_standalone": "lcr_pct"}
    return [seed(names[metric_id], value, entity=entity, period=period) for metric_id, value in PRIOR.items()]


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "state.sqlite"
        self.state = ComparableState(self.path, series=SERIES)
        self.records = {SLUG: served_record()}
        self.sent = []

    def tearDown(self):
        self.folder.cleanup()

    def fetch(self, slug):
        return copy.deepcopy(self.records[slug])

    def sender(self, url, body, headers):
        self.sent.append((url, body, headers))
        return True

    def seed(self, records, **options):
        return seed_comparatives(self.state, records, series=options.pop("series", SERIES), now=NOW, **options)

    def run_pass(self, now=NOW, **options):
        args = dict(state=self.state, key=KEY, key_id="k1", institutions=[SLUG], fetch=self.fetch, now=now)
        args.update(options)
        return run_preset("nbfc_quarterly", **args)

    @staticmethod
    def rules(result, slug=SLUG):
        subject = next(item for item in result["run"]["subjects"] if item["slug"] == slug)
        return subject


class PresetTests(unittest.TestCase):
    def test_preset_holds_thresholds_as_data(self):
        preset = load_preset("nbfc_quarterly")
        rules = {rule["id"]: rule for rule in preset["watchlist"]["rules"]}
        self.assertEqual({rule["type"] for rule in rules.values()}, {"threshold", "change"})
        self.assertEqual((rules["crar-below-floor"]["op"], rules["crar-below-floor"]["value"]), ("<", 15.0))
        self.assertEqual((rules["lcr-below-floor"]["op"], rules["lcr-below-floor"]["value"]), ("<", 100.0))
        self.assertEqual(rules["crar-qoq-drop"]["value"], -2.0)
        self.assertEqual(rules["gnpa-qoq-rise"]["value"], 0.5)
        self.assertEqual(rules["stage3-qoq-rise"]["metric"], "gross_stage3_pct_standalone")
        self.assertEqual(rules["lcr-qoq-drop"]["value"], -25.0)
        floor = preset["parameters"]["crar_floor"]
        self.assertIn("reviewer confirms", floor["note"])
        self.assertEqual((floor["source"], floor["source_status"]), (None, "needs_source"))

    def test_render_applies_overrides_and_refuses_bad_ones(self):
        watchlist, effective = render("nbfc_quarterly", institutions=[SLUG], params={"crar_floor": 12, "lcr_drop_pp": 30})
        rules = {rule["id"]: rule for rule in watchlist["rules"]}
        self.assertEqual((rules["crar-below-floor"]["value"], rules["lcr-qoq-drop"]["value"]), (12.0, -30.0))
        self.assertEqual(effective["crar_floor"], 12.0)
        self.assertEqual(watchlist["institutions"], [SLUG])
        for params in ({"crar_floor": 150}, {"nope": 1}, {"gnpa_rise_pp": float("nan")}, {"crar_floor": True}):
            with self.assertRaises(ValueError):
                render("nbfc_quarterly", params=params)

    def test_preset_rule_values_must_match_their_parameters(self):
        preset = copy.deepcopy(load_preset("nbfc_quarterly"))
        preset["watchlist"]["rules"][0]["value"] = 9.0
        with self.assertRaises(ValueError):
            load_preset(preset)
        preset = copy.deepcopy(load_preset("nbfc_quarterly"))
        preset["series"]["crar_pct_standalone"]["statement_scope"] = "consolidated"
        with self.assertRaises(ValueError):
            load_preset(preset)

    def test_previous_quarter_end(self):
        self.assertEqual(previous_quarter_end("2026-09-30"), "2026-06-30")
        self.assertEqual(previous_quarter_end("2026-03-31"), "2025-12-31")
        self.assertEqual(previous_quarter_end("2026-12-31"), "2026-09-30")
        self.assertIsNone(previous_quarter_end("2026-08-31"))


class SeedTests(Case):
    def test_seeds_keep_their_source_receipt(self):
        summary = self.seed(prior_records())
        self.assertEqual((len(summary["seeded"]), summary["refused"], summary["skipped"]), (4, [], []))
        receipt = self.state.seed_receipt(summary["seeded"][0]["receipt_id"])
        self.assertEqual(receipt["source"]["sha256"], hashlib.sha256(b"synthetic test filing").hexdigest())
        self.assertEqual(receipt["source"]["retrieved_utc"], "2026-11-20T09:00:00Z")
        self.assertEqual(receipt["subject"], "review_slug:" + SLUG)
        self.assertFalse(receipt["authority"]["score_authority"])
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT metric_id, observation_id FROM observations ORDER BY metric_id").fetchall()
        self.assertEqual([row[0] for row in rows], sorted(PRIOR))
        self.assertTrue(all(row[1].startswith("seed:") for row in rows))
        again = self.seed(prior_records())
        self.assertEqual((again["seeded"], {item["reason"] for item in again["skipped"]}), ([], {"already seeded"}))

    def test_statement_scopes_are_never_mixed(self):
        summary = self.seed([seed("crar_pct", 23.0, scope="consolidated"),
                             seed("crar_pct_consolidated", 23.0, scope="standalone"),
                             seed("gnpa_pct", 1.0, scope="issuer_reported")])
        self.assertEqual(summary["seeded"], [])
        reasons = [item["reason"] for item in summary["refused"]]
        self.assertIn("never mixed", reasons[0])
        self.assertIn("names the consolidated scope", reasons[1])
        self.assertIn("statement_scope must be one of", reasons[2])
        generic = self.seed([seed("crar_pct", 23.0, scope="consolidated")], series=None)
        self.assertEqual(generic["seeded"][0]["metric_id"], "crar_pct_consolidated")

    def test_units_are_never_mixed_or_converted(self):
        self.assertIn("never mixed or converted",
                      self.seed([seed("crar_pct", 0.24, unit="ratio")])["refused"][0]["reason"])
        within = self.seed([seed("tier1_pct", 20.0), seed("tier1_pct", 2000, unit="bps", period="2026-03-31")],
                           series=None)
        self.assertEqual(len(within["refused"]), 2)
        self.assertEqual(self.seed([seed("tier1_pct", 20.0)], series=None)["refused"], [])
        later = self.seed([seed("tier1_pct", 0.2, unit="ratio", period="2026-03-31")], series=None)
        self.assertIn("local history keeps tier1_pct_standalone as percent", later["refused"][0]["reason"])

    def test_conflicts_clocks_and_sources_are_refused(self):
        summary = self.seed([seed("crar_pct", 24.0), seed("crar_pct", 24.5), seed("gnpa", 1.2), seed("gnpa", 1.2)])
        self.assertEqual(len(summary["refused"]), 2)
        self.assertEqual([item["reason"] for item in summary["skipped"]], ["duplicate of an earlier record"])
        self.assertIn("seeds never overwrite", self.seed([seed("gnpa", 1.3)])["refused"][0]["reason"])
        bad = [seed("lcr", 190.0, retrieved="2026-05-01T00:00:00Z"),
               seed("lcr", 190.0, period="2027-03-31", retrieved="2027-04-30T00:00:00Z"),
               seed("lcr", 190.0, retrieved="2026-11-20T09:00:00"),
               dict(seed("lcr", 190.0), value="190"),
               dict(seed("lcr", 190.0), source={"url": "http://filings.example.invalid/x.pdf", "sha256": "a" * 64,
                                                "retrieved_utc": "2026-11-20T09:00:00Z"}),
               dict(seed("lcr", 190.0), source={"url": "https://filings.example.invalid/x.pdf", "sha256": "abc",
                                                "retrieved_utc": "2026-11-20T09:00:00Z"}),
               {k: v for k, v in seed("lcr", 190.0).items() if k != "source"}]
        refused = self.seed(bad)["refused"]
        self.assertEqual(len(refused), len(bad))
        self.assertIn("retrieved before its period ended", refused[0]["reason"])
        self.assertIn("after this run", refused[1]["reason"])

    def test_entities_resolve_exactly_and_dry_run_writes_nothing(self):
        self.assertIn("not a canonical id or review slug",
                      self.seed([seed("crar_pct", 24.0, entity="Example NBFC Limited")])["refused"][0]["reason"])
        snapshot = Snapshot([{"id": CANONICAL, "kind": "inst", "label": "Example NBFC Limited",
                              "keys": {"review_slug": SLUG}}], source="synthetic")
        dry = self.seed([seed("crar_pct", 24.0, entity="Example NBFC Limited")], snapshot=snapshot, dry_run=True)
        self.assertEqual(dry["seeded"][0]["subject"], CANONICAL)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0)

    def test_issuer_filings_result_object_is_accepted(self):
        records = [dict(item, label="synthetic") for item in prior_records()]
        summary = self.seed({"records": records, "job": "issuer_filings"})
        self.assertEqual(len(summary["seeded"]), 4)
        self.assertEqual(summary["ignored_fields"], ["job", "label"])


class RunTests(Case):
    def test_seeded_prior_quarter_fires_the_expected_change_rules(self):
        self.seed(prior_records())
        result = self.run_pass()
        subject = self.rules(result)
        self.assertEqual(sorted(subject["new_alerts"]), ["crar-qoq-drop", "gnpa-qoq-rise"])
        self.assertEqual(subject["unknown"], [])
        receipt = self.state.receipt(subject["receipt_id"])
        states = {item["rule_id"]: item["state"] for item in receipt["partitions"]["public"]["rules"]}
        self.assertEqual(states, {"crar-below-floor": "not_fired", "lcr-below-floor": "not_fired",
                                  "crar-qoq-drop": "fired", "gnpa-qoq-rise": "fired",
                                  "stage3-qoq-rise": "not_fired", "lcr-qoq-drop": "not_fired"})
        self.assertEqual(verify(receipt, KEY), [])
        by_rule = {alert["rule"]["rule_id"]: alert for alert in result["alerts"]}
        crar = by_rule["crar-qoq-drop"]
        self.assertEqual(crar["rule"]["value"], -2.5)
        self.assertEqual(crar["comparison"]["prior"]["origin"], "seed")
        self.assertEqual(crar["comparison"]["prior"]["period_end"], "2026-06-30")
        self.assertEqual(crar["comparison"]["prior"]["source"]["url"],
                         "https://filings.example.invalid/synthetic-test-data/q1-fy27.pdf")
        self.assertEqual(crar["comparison"]["current"]["origin"], "monitor")
        self.assertEqual(crar["preset"]["parameters"]["crar_floor"], 15.0)
        self.assertEqual(result["delivery"]["mode"], "artifact_only")
        self.assertEqual(self.sent, [])
        quiet = self.run_pass(now=NOW + timedelta(days=7))
        self.assertEqual((self.rules(quiet)["new_alerts"], quiet["alerts"]), ([], []))

    def test_two_served_quarters_compare_without_any_seed(self):
        self.records[SLUG] = served_record(PRIOR, period="2026-06-30")
        first = self.run_pass(now=NOW - timedelta(days=5))
        self.assertEqual(self.rules(first)["new_alerts"], [])
        self.records[SLUG] = served_record()
        second = self.run_pass()
        self.assertEqual(sorted(self.rules(second)["new_alerts"]), ["crar-qoq-drop", "gnpa-qoq-rise"])
        prior = second["comparisons"][SLUG]["crar_pct_standalone"]["prior"]
        self.assertEqual((prior["origin"], prior["period_end"]), ("monitor", "2026-06-30"))

    def test_missing_prior_period_is_insufficient_history_not_an_alert(self):
        result = self.run_pass()
        subject = self.rules(result)
        self.assertEqual(subject["new_alerts"], [])
        self.assertEqual(sorted(subject["unknown"]), ["crar-qoq-drop", "gnpa-qoq-rise", "lcr-qoq-drop",
                                                      "stage3-qoq-rise"])
        statuses = {entry["status"] for entry in result["comparisons"][SLUG].values()}
        self.assertEqual(statuses, {"insufficient_history"})
        self.assertIn("no 2026-06-30 value", result["comparisons"][SLUG]["crar_pct_standalone"]["reason"])
        self.assertEqual(result["alerts"], [])

    def test_a_non_adjacent_prior_quarter_is_never_used(self):
        self.seed(prior_records(period="2026-03-31"))
        result = self.run_pass()
        self.assertEqual(self.rules(result)["new_alerts"], [])
        self.assertEqual(result["comparisons"][SLUG]["crar_pct_standalone"]["status"], "insufficient_history")

    def test_consolidated_seed_never_pairs_with_standalone_current(self):
        self.seed([seed("crar_pct", 30.0, scope="consolidated")], series=None)
        result = self.run_pass()
        self.assertNotIn("crar-qoq-drop", self.rules(result)["new_alerts"])
        self.assertIn("crar-qoq-drop", self.rules(result)["unknown"])

    def test_threshold_floors_fire_and_follow_parameters(self):
        self.records[SLUG] = served_record(dict(CURRENT, crar_pct_standalone=13.0, lcr_pct_standalone=80.0))
        result = self.run_pass()
        self.assertEqual(sorted(self.rules(result)["new_alerts"]), ["crar-below-floor", "lcr-below-floor"])
        self.assertNotIn("comparison", result["alerts"][0])
        lower = self.run_pass(state=ComparableState(Path(self.folder.name) / "other.sqlite"),
                              params={"crar_floor": 12, "lcr_floor": 75})
        self.assertEqual(self.rules(lower)["new_alerts"], [])

    def test_served_unit_change_is_suppressed_not_alerted(self):
        self.seed(prior_records())
        self.records[SLUG] = served_record(dict(CURRENT, lcr_pct_standalone=1.7))
        self.records[SLUG]["metrics"][-1]["unit"] = "ratio"
        result = self.run_pass()
        self.assertIn("lcr-below-floor", self.rules(result)["new_alerts"])
        self.assertEqual([item["rule_id"] for item in result["suppressed"]], ["lcr-below-floor"])
        self.assertNotIn("lcr-below-floor", [alert["rule"]["rule_id"] for alert in result["alerts"]])
        self.assertEqual(result["comparisons"][SLUG]["lcr_pct_standalone"]["status"], "not_comparable")
        self.assertIn("lcr-qoq-drop", self.rules(result)["unknown"])

    def test_overdue_current_value_is_never_compared(self):
        self.seed(prior_records())
        self.records[SLUG] = served_record(status="overdue")
        result = self.run_pass()
        self.assertEqual(self.rules(result)["new_alerts"], [])
        self.assertEqual(result["comparisons"][SLUG]["gnpa_pct_standalone"]["status"], "no_current_value")

    def test_records_without_an_ontology_id_use_the_review_slug(self):
        self.records[SLUG] = served_record(ontology_id=None)
        self.seed(prior_records())
        result = self.run_pass()
        self.assertEqual(sorted(self.rules(result)["new_alerts"]), ["crar-qoq-drop", "gnpa-qoq-rise"])

    def test_canonical_record_pairs_with_slug_seeds_and_served_value_wins(self):
        self.seed(prior_records() + [seed("gnpa", 1.0, period="2026-09-30")])
        result = self.run_pass()
        self.assertEqual(result["superseded_seeds"], [])
        self.assertEqual(result["comparisons"][SLUG]["gnpa_pct_standalone"]["current"]["origin"], "monitor")
        self.assertEqual(result["comparisons"][SLUG]["gnpa_pct_standalone"]["delta"], 0.6)
        other = ComparableState(Path(self.folder.name) / "canonical.sqlite", series=SERIES)
        seed_comparatives(other, [seed("gnpa", 1.0, entity=CANONICAL, period="2026-09-30")], series=SERIES, now=NOW)
        replaced = self.run_pass(state=other)
        self.assertEqual(replaced["superseded_seeds"][0]["seeded_value"], 1.0)
        self.assertEqual(replaced["superseded_seeds"][0]["served_value"], 1.8)

    def test_webhooks_post_signed_bodies_and_never_store_the_url(self):
        self.seed(prior_records())
        result = self.run_pass(webhook_url=HOOK, secret=SECRET, sender=self.sender)
        self.assertEqual(result["delivery"]["mode"], "webhook")
        self.assertEqual(len(self.sent), 2)
        url, body, headers = self.sent[0]
        self.assertEqual(url, HOOK)
        self.assertTrue(verify_webhook(headers, body, SECRET, now=NOW.timestamp()))
        self.assertEqual(json.loads(body)["type"], "liquilens.overlay-alert.v1")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual({row[0] for row in db.execute("SELECT url FROM outbox")}, {REDACTED_URL})
        self.assertEqual(result["delivery"]["outbox"]["delivered"], 2)
        with self.assertRaises(ValueError):
            self.run_pass(webhook_url="http://hooks.example.invalid/x", secret=SECRET)


class CliTests(Case):
    def test_seed_and_run_preset_commands_write_artifacts_when_no_secret(self):
        folder = Path(self.folder.name)
        (folder / "comparatives.json").write_text(json.dumps({"records": prior_records()}), encoding="utf-8")
        (folder / "bad.json").write_text(json.dumps([seed("crar_pct", 24.0, scope="consolidated")]), encoding="utf-8")
        state = str(folder / "cli.sqlite")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["seed", "--preset", "nbfc_quarterly", "--state", state,
                                   "--comparatives", str(folder / "comparatives.json")]), 0)
        self.assertEqual(len(json.loads(out.getvalue())["seeded"]), 4)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["seed", "--preset", "nbfc_quarterly", "--state", state,
                                   "--comparatives", str(folder / "bad.json")]), 1)
        env = {key: value for key, value in os.environ.items()
               if key not in ("LIQUILENS_RECEIPT_KEY", "LIQUILENS_WEBHOOK_SECRET", "LIQUILENS_NBFC_WEBHOOK_URL")}
        with patch.dict(os.environ, env, clear=True), \
                patch("financial_evidence.overlay.comparatives.fetch_record", self.fetch), \
                redirect_stdout(io.StringIO()) as out:
            code = main(["run-preset", "--state", state, "--institutions", SLUG, "--out", str(folder / "out"),
                         "--ephemeral-key-if-missing"])
        self.assertEqual(code, 0)
        result = json.loads(out.getvalue())
        self.assertTrue(result["receipt_key"].startswith("ephemeral"))
        self.assertEqual(result["delivery"]["mode"], "artifact_only")
        alerts = json.loads((folder / "out" / "alerts.json").read_text())
        self.assertEqual(sorted(alert["rule"]["rule_id"] for alert in alerts), ["crar-qoq-drop", "gnpa-qoq-rise"])
        self.assertIn("| example-nbfc | crar_pct_standalone | compared |", (folder / "out" / "report.md").read_text())
        self.assertEqual(len(list((folder / "out" / "receipts").glob("*.json"))), 1)
        with patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["run-preset", "--state", state, "--institutions", SLUG]), 2)
        self.assertIn("LIQUILENS_RECEIPT_KEY", err.getvalue())

    def test_run_preset_posts_when_url_and_secret_are_set(self):
        self.seed(prior_records())
        env = {"LIQUILENS_RECEIPT_KEY": KEY.decode(), "LIQUILENS_WEBHOOK_SECRET": SECRET,
               "LIQUILENS_NBFC_WEBHOOK_URL": HOOK}
        with patch.dict(os.environ, env), \
                patch("financial_evidence.overlay.comparatives.fetch_record", self.fetch), \
                patch("financial_evidence.overlay.comparatives.post", self.sender), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["run-preset", "--state", str(self.path), "--institutions", SLUG]), 0)
        self.assertEqual(json.loads(out.getvalue())["delivery"]["mode"], "webhook")
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn(HOOK, out.getvalue())


class WorkflowTests(unittest.TestCase):
    workflow = (ROOT / ".github/workflows/nbfc-change-alerts.yml").read_text(encoding="utf-8")

    def test_schedule_dispatch_and_least_privilege(self):
        self.assertRegex(self.workflow, r"(?m)^  schedule:\n    - cron: '[0-9]+ [0-9]+ \* \* [0-6]'")
        self.assertIn("  workflow_dispatch:", self.workflow)
        self.assertIn("permissions:\n  contents: read\n  actions: read\n", self.workflow)
        self.assertIn("persist-credentials: false", self.workflow)
        for line in re.findall(r"uses: (\S+)", self.workflow):
            self.assertRegex(line, r"@[0-9a-f]{40}$")

    def test_secrets_by_name_only_and_nothing_destructive(self):
        names = set(re.findall(r"\$\{\{\s*secrets\.([A-Z0-9_]+)\s*\}\}", self.workflow))
        self.assertEqual(names, {"LIQUILENS_RECEIPT_KEY", "LIQUILENS_WEBHOOK_SECRET", "LIQUILENS_NBFC_WEBHOOK_URL"})
        self.assertEqual(self.workflow.count("secrets."), 3)
        for word in ("rm -rf", "git push", "--force", "gh release", "gh api -X DELETE", "delete", "contents: write"):
            self.assertNotIn(word, self.workflow)
        for block in re.findall(r"run: \|\n((?:          .*\n|\n)+)", self.workflow):
            self.assertNotIn("${{", block)


class DocsTests(unittest.TestCase):
    def test_docs_use_plain_dashes(self):
        for path in (ROOT / "docs/overlay/nbfc-change-alerts.md",
                     ROOT / "src/financial_evidence/overlay/presets/nbfc_quarterly.json"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("—", text)
            self.assertNotIn("–", text)


if __name__ == "__main__":
    unittest.main()
