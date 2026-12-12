"""Offline tests for E2B upgrades 4 to 6: review packets, the demo feed and the co-op census audit.

Every institution value here is synthetic and clearly fake. No E2B key or network is needed.
"""

import base64
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from financial_evidence import e2b  # noqa: E402
from financial_evidence.e2b import census, demo, review_packet as rp  # noqa: E402

GENERATED = "2026-12-12T00:00:00+00:00"
BOARD = {"as_of": "2026-12-01", "rows": [{"slug": "fake-covered-bank"}, {"slug": "fake-other-bank"}]}
MONITOR = {
    "schema": "liquilens.institution-monitoring.v1", "as_of": "2026-12-10",
    "rows": [{"slug": "fake-covered-bank", "name": "Fake Covered Bank", "status": "insufficient_visibility",
              "latest_period": "2026-09-30", "coverage_complete": False, "warnings": ["Synthetic warning"],
              "gaps": [{"category": "deposits", "field": "withdrawals", "status": "unavailable",
                        "reason": "No current reviewed disclosure", "action": "Review original filing"}]},
             {"slug": "fake-uncovered-nbfc", "name": "Fake Uncovered NBFC", "gaps": []}],
    "not_covered": ["fake-unknown-coop"],
}


def fake_record(name="Fake Covered Bank", **extra):
    record = {
        "name": name, "sector": "fake-sector", "institution_type": "fake-type", "period_end": "2026-09-30",
        "publication_date": "2026-10-30", "sources": ["https://filings.example/fake-q2.pdf"],
        "metrics": {
            "gnpa_pct": {"value": 9.99, "unit": "percent", "status": "observed", "basis": "fake basis"},
            "nnpa_pct": {"value": None, "unit": "percent", "status": "not_disclosed"},
            "casa_pct": {"value": 11.11, "unit": "percent", "status": "observed", "as_of": "2026-06-30",
                         "source_url": "https://filings.example/fake-casa.pdf"},
        },
    }
    record.update(extra)
    return record


def receipt(url, letter="a"):
    return {"url": url, "sha256": letter * 64, "bytes": 10, "retrieved_utc": GENERATED}


class ReviewPacketAssemblyTests(unittest.TestCase):
    def packet(self, slug="fake-covered-bank", **kwargs):
        values = dict(record=fake_record(), monitor=MONITOR, board=BOARD)
        values.update(kwargs)
        return rp.assemble_packet(slug, GENERATED, **values)

    def gap_keys(self, packet):
        return {(gap["area"], gap["field"], gap["status"]) for gap in packet["gaps"]}

    def test_metrics_keep_source_and_as_of_and_withhold_unobserved_values(self):
        packet = self.packet()
        metrics = {row["metric"]: row for row in packet["metrics"]}
        self.assertEqual([row["metric"] for row in packet["metrics"]], ["gnpa_pct", "nnpa_pct", "casa_pct"])
        self.assertEqual(metrics["gnpa_pct"]["value"], 9.99)
        self.assertEqual(metrics["gnpa_pct"]["as_of"], "2026-09-30")
        self.assertEqual(metrics["gnpa_pct"]["as_of_basis"], "record_period_end")
        self.assertEqual(metrics["gnpa_pct"]["source"], "https://filings.example/fake-q2.pdf")
        self.assertEqual(metrics["gnpa_pct"]["source_basis"], "record_sources")
        self.assertEqual(metrics["casa_pct"]["as_of"], "2026-06-30")
        self.assertEqual(metrics["casa_pct"]["source"], "https://filings.example/fake-casa.pdf")
        self.assertEqual(metrics["casa_pct"]["source_basis"], "metric")
        self.assertIsNone(metrics["nnpa_pct"]["value"])
        self.assertEqual(metrics["nnpa_pct"]["status"], "not_disclosed")
        self.assertEqual(packet["disclaimer"], rp.DISCLAIMER)
        self.assertIn("not a score", packet["disclaimer"])

    def test_gaps_are_listed_explicitly(self):
        keys = self.gap_keys(self.packet())
        self.assertIn(("metric", "nnpa_pct", "not_disclosed"), keys)
        self.assertIn(("metric", "crar_pct", "absent_from_record"), keys)
        self.assertIn(("deposits", "withdrawals", "unavailable"), keys)
        self.assertIn(("supervisory", None, "not_in_reads"), keys)
        monitor_gap = next(g for g in self.packet()["gaps"] if g["origin"] == "monitor")
        self.assertEqual(monitor_gap["review_step"], "Review original filing")

    def test_metric_without_any_date_or_source_is_a_gap(self):
        record = fake_record(period_end=None, sources=[])
        keys = self.gap_keys(self.packet(record=record))
        self.assertIn(("metric", "gnpa_pct", "no_as_of"), keys)
        self.assertIn(("metric", "gnpa_pct", "no_source"), keys)

    def test_restricted_rights_withhold_values(self):
        packet = self.packet(record=fake_record(rights_status="restricted"))
        self.assertTrue(all(row["value"] is None for row in packet["metrics"]))
        self.assertIn(("rights", "rights_status", "restricted"), self.gap_keys(packet))

    def test_not_covered_upstream_packet_still_builds_from_other_reads(self):
        packet = self.packet(slug="fake-uncovered-nbfc", record=fake_record("Fake Uncovered NBFC"),
                             packet={"status": "not_covered"}, packet_requested=True)
        coverage = packet["coverage"]["review_packet"]
        self.assertEqual(coverage["status"], "not_covered")
        self.assertEqual(coverage["basis"], "review_packet")
        self.assertIn("fresh vetted Failure Radar dossier", coverage["note"])
        self.assertIn(("review_packet", None, "not_covered"), self.gap_keys(packet))
        self.assertEqual(packet["identity"]["name"], "Fake Uncovered NBFC")
        self.assertEqual(packet["metrics"][0]["value"], 9.99)
        self.assertEqual(packet["coverage"]["monitor"]["status"], "tracked")

    def test_not_covered_survives_an_http_error_with_a_json_body(self):
        packet = self.packet(packet={"status": "not_covered"}, packet_error="HTTPError 404", packet_requested=True)
        self.assertEqual(packet["coverage"]["review_packet"]["status"], "not_covered")
        self.assertIn("HTTPError 404", packet["coverage"]["review_packet"]["note"])

    def test_covered_and_unreadable_upstream_packets(self):
        covered = self.packet(packet={"packet": {"status": "covered"}}, packet_requested=True)
        self.assertEqual(covered["coverage"]["review_packet"]["status"], "covered")
        self.assertNotIn("review_packet", {gap["area"] for gap in covered["gaps"]})
        failed = self.packet(packet_error="URLError", packet_requested=True)
        self.assertEqual(failed["coverage"]["review_packet"]["status"], "unavailable")

    def test_board_is_the_fallback_coverage_basis(self):
        off_board = self.packet(slug="fake-uncovered-nbfc")
        self.assertEqual(off_board["coverage"]["review_packet"]["status"], "not_covered")
        self.assertEqual(off_board["coverage"]["review_packet"]["basis"], "failure_radar_board")
        self.assertFalse(off_board["coverage"]["failure_radar_board"]["listed"])
        on_board = self.packet()
        self.assertEqual(on_board["coverage"]["review_packet"]["status"], "unknown")
        self.assertTrue(on_board["coverage"]["failure_radar_board"]["listed"])
        unknown_shape = self.packet(board={"as_of": "2026-12-01", "summary": {}})
        self.assertIsNone(unknown_shape["coverage"]["failure_radar_board"]["listed"])
        self.assertEqual(unknown_shape["coverage"]["review_packet"]["basis"], "none")

    def test_missing_record_and_monitor_states(self):
        packet = self.packet(slug="fake-unknown-coop", record=None, record_error="HTTPError 404")
        self.assertEqual(packet["metrics"], [])
        self.assertEqual(packet["coverage"]["institution_record"], "unavailable")
        self.assertEqual(packet["coverage"]["monitor"]["status"], "not_covered")
        self.assertIn(("institution_record", None, "unavailable"), self.gap_keys(packet))
        named_by_monitor = self.packet(record=None, record_error="URLError")
        self.assertEqual(named_by_monitor["identity"]["name"], "Fake Covered Bank")
        self.assertEqual(named_by_monitor["identity"]["name_source"], "monitor")
        not_requested = self.packet(monitor=None, monitor_requested=False)
        self.assertEqual(not_requested["coverage"]["monitor"]["status"], "not_requested")

    def test_supervisory_notes_are_bounded_data(self):
        notes = [{"date": "2026-01-01", "text": "Synthetic penalty note " + "x" * 900}]
        packet = self.packet(record=fake_record(penalties=notes))
        self.assertEqual(packet["supervisory_notes"][0]["key"], "penalties")
        self.assertLessEqual(len(packet["supervisory_notes"][0]["value"][0]["text"]), rp.TEXT_LIMIT)
        self.assertNotIn("supervisory", {gap["area"] for gap in packet["gaps"]})

    def test_receipts_are_deduplicated(self):
        url = rp.MONITOR_WATCHLIST + "?slugs=fake-covered-bank"
        packet = self.packet(receipts=[receipt(url), receipt(url), receipt(rp.FAILURE_RADAR_BOARD, "b"), None])
        self.assertEqual([item["url"] for item in packet["receipts"]], [url, rp.FAILURE_RADAR_BOARD])
        self.assertEqual(set(packet["receipts"][0]), {"url", "sha256", "retrieved_utc", "bytes"})


class ReviewPacketMarkdownTests(unittest.TestCase):
    def test_markdown_has_every_section_and_escapes_upstream_text(self):
        record = fake_record("Fake | Bank <b>", penalties=["Synthetic | note"])
        packets = [rp.assemble_packet("fake-covered-bank", GENERATED, record=record, monitor=MONITOR, board=BOARD,
                                      receipts=[receipt(rp.FAILURE_RADAR_BOARD)]),
                   rp.assemble_packet("fake-unknown-coop", GENERATED, record_error="HTTPError 404", monitor=MONITOR,
                                      board=BOARD)]
        text = rp.render_markdown(packets)
        for heading in ("## Identity", "## Period", "## Coverage", "## Metrics", "## Gaps",
                        "## Supervisory and enforcement notes", "## Receipts"):
            self.assertEqual(text.count(heading), 2, heading)
        self.assertIn("> " + rp.DISCLAIMER, text)
        self.assertIn("Fake \\| Bank &lt;b&gt;", text)
        self.assertNotIn("<b>", text)
        self.assertIn("| Gross NPA ratio | 9.99 | percent | observed | 2026-09-30 | https://filings.example/fake-q2.pdf |", text)
        self.assertIn("**not_covered**", text)
        self.assertIn("No metrics in these reads.", text)
        self.assertNotIn("\u2014", text)
        self.assertNotIn("\u2013", text)
        self.assertEqual(rp.render_markdown(packets[0]), rp.render_markdown([packets[0]]))

    def test_markdown_from_envelope(self):
        packets = [rp.assemble_packet("fake-covered-bank", GENERATED, record=fake_record())]
        envelope = {"result": rp.packet_result(packets)}
        self.assertEqual(rp.markdown_from_envelope(envelope), rp.render_markdown(packets))
        with self.assertRaises(ValueError):
            rp.markdown_from_envelope({"result": {"schema": "other"}})


def fake_reader(documents, failures=()):
    """read(url) -> (document, receipt, error) over a dict of synthetic documents."""
    calls = []

    def read(url):
        calls.append(url)
        for prefix, error_doc in failures:
            if url.startswith(prefix):
                return error_doc, None, "HTTPError 404"
        if url in documents:
            return documents[url], receipt(url), None
        return None, None, "URLError"
    return read, calls


class ReviewPacketJobTests(unittest.TestCase):
    def test_job_builds_compiles_and_validates(self):
        job = e2b.build("review_packet", slugs=["Fake-Covered-Bank", "fake-uncovered-nbfc"])
        compile(job.code, "<review_packet>", "exec")
        self.assertEqual(job.hosts, ("api.liquilens.in",))
        self.assertEqual(job.params["slugs"], ["fake-covered-bank", "fake-uncovered-nbfc"])
        self.assertIsNone(job.params["packet_url"])
        self.assertTrue(job.params["record_base"].endswith("/api/experimental/v1/banking/institutions"))
        for bad in ("http://api.liquilens.in/x/{slug}", "https://evil.example/{slug}", "https://api.liquilens.in/x",
                    "https://api.liquilens.in/{slug}/{slug}", "https://api.liquilens.in/x/{slug}#f",
                    "https://api.liquilens.in/x/{other}/{slug}"):
            with self.assertRaises(ValueError, msg=bad):
                e2b.build("review_packet", slugs=["fake-covered-bank"], packet_url=bad)
        with self.assertRaises(ValueError):
            e2b.build("review_packet", slugs=["fake-%d" % i for i in range(11)])
        ok = e2b.build("review_packet", slugs=["fake-covered-bank"], packet_url="https://api.liquilens.in/v1/packet/{slug}",
                       include_monitor=False, include_board=False)
        self.assertIsNone(ok.params["monitor_url"])
        self.assertIsNone(ok.params["board_url"])

    def test_routes_match_the_ones_already_used_in_the_repo(self):
        from financial_evidence import workflows
        self.assertEqual(rp.MONITOR_WATCHLIST, workflows.MONITOR)
        self.assertEqual(rp.FAILURE_RADAR_BOARD, "https://api.liquilens.in/api/failure-radar/board")

    def test_collect_packets_reads_each_route_once_per_batch(self):
        params = rp.packet_params(["fake-covered-bank", "fake-uncovered-nbfc", "fake-unknown-coop"],
                                  packet_url="https://api.liquilens.in/v1/packet/{slug}")
        monitor_url = rp.MONITOR_WATCHLIST + "?slugs=fake-covered-bank%2Cfake-uncovered-nbfc%2Cfake-unknown-coop"
        documents = {
            rp.FAILURE_RADAR_BOARD: BOARD, monitor_url: MONITOR,
            params["record_base"] + "/fake-covered-bank": fake_record(),
            params["record_base"] + "/fake-uncovered-nbfc": fake_record("Fake Uncovered NBFC"),
            "https://api.liquilens.in/v1/packet/fake-covered-bank": {"status": "covered"},
        }
        read, calls = fake_reader(documents, failures=[("https://api.liquilens.in/v1/packet/fake-u", {"status": "not_covered"})])
        packets = rp.collect_packets(params, read, GENERATED)
        self.assertEqual(calls.count(monitor_url), 1)
        self.assertEqual(calls.count(rp.FAILURE_RADAR_BOARD), 1)
        statuses = [p["coverage"]["review_packet"]["status"] for p in packets]
        self.assertEqual(statuses, ["covered", "not_covered", "not_covered"])
        self.assertEqual(packets[2]["coverage"]["institution_record"], "unavailable")
        result = rp.packet_result(packets)
        self.assertEqual(result["review_packet_status_counts"], {"covered": 1, "not_covered": 2})
        self.assertEqual(len(packets[0]["receipts"]), 4)

    def test_job_body_runs_offline_with_fake_reads(self):
        job = e2b.build("review_packet", slugs=["fake-covered-bank"])
        documents = {rp.FAILURE_RADAR_BOARD: BOARD, rp.MONITOR_WATCHLIST + "?slugs=fake-covered-bank": MONITOR,
                     job.params["record_base"] + "/fake-covered-bank": fake_record()}
        emitted = []

        def fetch_json(url):
            if url not in documents:
                raise OSError("offline")
            return documents[url], receipt(url)
        namespace = {"PARAMS": job.params, "fetch_json": fetch_json, "now_utc": lambda: GENERATED,
                     "emit": emitted.append, "_json": json, "_hashlib": hashlib}
        exec(compile(job.body, "<body>", "exec"), namespace)
        result = emitted[0]
        self.assertEqual(result["schema"], rp.RESULT_SCHEMA)
        self.assertEqual(result["packets"][0]["identity"]["name"], "Fake Covered Bank")
        self.assertIn("# Review packet: Fake Covered Bank (fake-covered-bank)", result["markdown"])
        json.dumps(result)


class DemoTests(unittest.TestCase):
    def test_default_slugs_and_job(self):
        self.assertEqual(demo.DEFAULT_SLUGS, ("muthoot-finance", "manappuram-finance",
                                              "kalupur-commercial-co-operative-bank"))
        job = e2b.build("demo")
        compile(job.code, "<demo>", "exec")
        self.assertEqual(job.params["slugs"], list(demo.DEFAULT_SLUGS))
        self.assertEqual(job.hosts, ("api.liquilens.in",))
        other = e2b.build("demo", slugs=["fake-covered-bank"])
        self.assertEqual(other.params["slugs"], ["fake-covered-bank"])
        self.assertEqual(e2b.build("demo", slugs="fake-covered-bank").params["slugs"], ["fake-covered-bank"])

    def test_compact_shape(self):
        packets = [rp.assemble_packet("fake-covered-bank", GENERATED, record=fake_record(), monitor=MONITOR, board=BOARD,
                                      receipts=[receipt(rp.FAILURE_RADAR_BOARD)]),
                   rp.assemble_packet("fake-unknown-coop", GENERATED, record_error="HTTPError 404", board=BOARD,
                                      monitor=MONITOR, packet={"status": "not_covered"}, packet_requested=True)]
        page = demo.compact_demo(packets, GENERATED)
        self.assertEqual(demo.validate_demo(page), [])
        self.assertEqual(set(page), {"schema", "generated_utc", "sample", "banner", "disclaimer", "api_base", "institutions"})
        first = page["institutions"][0]
        self.assertEqual(set(first), {"slug", "name", "period_end", "review_packet", "review_packet_note", "monitor",
                                      "metrics", "gap_count", "gaps", "receipts"})
        self.assertEqual([m["metric"] for m in first["metrics"]], list(demo.DEMO_METRICS))
        self.assertEqual(first["metrics"][2]["status"], "absent_from_record")
        self.assertLessEqual(len(first["gaps"]), demo.DEMO_GAP_EXAMPLES)
        self.assertGreater(first["gap_count"], len(first["gaps"]))
        self.assertEqual(page["institutions"][1]["review_packet"], "not_covered")
        self.assertFalse(page["sample"])
        self.assertIsNone(page["banner"])
        self.assertLess(len(json.dumps(page)), 20_000)

    def test_validate_demo_catches_a_value_without_observed_status(self):
        page = demo.sample_page()
        page["institutions"][0]["metrics"][0]["status"] = "withheld"
        page["institutions"][1]["receipts"][0]["sha256"] = "nothex"
        problems = demo.validate_demo(page)
        self.assertTrue(any("without observed status" in p for p in problems))
        self.assertTrue(any("sha256" in p for p in problems))
        self.assertTrue(demo.validate_demo({"schema": "x"}))
        with self.assertRaises(ValueError):
            demo.page_from_envelope({"result": page})

    def test_job_body_emits_a_valid_page(self):
        job = e2b.build("demo", slugs=["fake-covered-bank"])
        documents = {job.params["record_base"] + "/fake-covered-bank": fake_record(),
                     rp.FAILURE_RADAR_BOARD: BOARD}
        emitted = []

        def fetch_json(url):
            if url not in documents:
                raise OSError("offline")
            return documents[url], receipt(url)
        exec(compile(job.body, "<body>", "exec"), {"PARAMS": job.params, "fetch_json": fetch_json, "now_utc": lambda: GENERATED,
                                                   "emit": emitted.append, "_json": json, "_hashlib": hashlib})
        self.assertEqual(demo.validate_demo(emitted[0]), [])
        self.assertEqual(demo.page_from_envelope({"result": emitted[0]})["institutions"][0]["slug"], "fake-covered-bank")


class DemoSiteTests(unittest.TestCase):
    html = (ROOT / "site/demo/index.html").read_text(encoding="utf-8")

    def test_sample_file_is_generated_and_marked(self):
        on_disk = (ROOT / "site/demo/sample.json").read_text(encoding="utf-8")
        self.assertEqual(on_disk, demo.sample_json(), "regenerate site/demo/sample.json from demo.sample_json()")
        page = json.loads(on_disk)
        self.assertTrue(page["sample"])
        self.assertTrue(page["banner"].startswith("Sample, not live."))
        self.assertEqual(demo.validate_demo(page), [])
        for item in page["institutions"]:
            self.assertTrue(item["slug"].startswith("sample-institution-"))
            self.assertIn("placeholder", item["name"] or "placeholder")
            for entry in item["receipts"]:
                self.assertTrue(entry["url"].startswith("https://example.invalid/"))
                self.assertEqual(entry["sha256"], "0" * 64)

    def test_page_is_static_accessible_and_pinned_by_csp(self):
        html = self.html
        self.assertIn('<html lang="en">', html)
        self.assertIn('class="skip" href="#main"', html)
        self.assertIn('role="status" aria-live="polite"', html)
        self.assertNotRegex(html, r"<script[^>]+src=")
        self.assertNotRegex(html, r"<link[^>]+stylesheet")
        self.assertNotIn("innerHTML", html)
        self.assertNotIn("\u2014", html)
        self.assertNotIn("\u2013", html)
        self.assertIn(rp.DISCLAIMER, html)
        csp = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', html).group(1)

        def digest(tag):
            body = re.search(rf"<{tag}>(.*?)</{tag}>", html, re.S).group(1)
            return "sha256-" + base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode()
        self.assertIn(f"script-src '{digest('script')}'", csp, "update the CSP script hash after editing the script")
        self.assertIn(f"style-src '{digest('style')}'", csp, "update the CSP style hash after editing the style")
        self.assertIn("default-src 'none'", csp)
        self.assertIn("connect-src 'self'", csp)
        self.assertRegex(html, r'<meta name="liquilens-proxy" content="">')

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_worker_and_page_script_with_node(self):
        done = subprocess.run(["node", "--test", str(ROOT / "tests/e2b_demo.test.mjs")], capture_output=True, text=True,
                              timeout=120, cwd=ROOT)
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])

    def test_worker_config_holds_no_secrets(self):
        worker = (ROOT / "integrations/cloudflare/demo-worker.js").read_text(encoding="utf-8")
        config = (ROOT / "integrations/cloudflare/wrangler.toml.example").read_text(encoding="utf-8")
        self.assertNotRegex(config, r"(?im)^\s*account_id\s*=")
        self.assertNotRegex(config + worker, r"(?i)(api[_-]?key|token|secret)\s*[:=]\s*[\"'][^\"']+")
        self.assertIn('if (request.method !== "GET")', worker)
        self.assertIn('redirect: "manual"', worker)


def census_rows():
    """Synthetic co-op census rows; every id and figure is fake."""
    return [
        {"id": "fake-dccb-clean", "name": "Fake Clean DCCB", "state": "Rajasthan", "as_of": "2026-03-31",
         "loans_outstanding": 50, "deposits": 80, "geography_link": "linked"},
        {"id": "fake-dccb-stale", "name": "Fake Stale DCCB", "state": "Rajasthan", "as_of": "2024-03-31",
         "loans_outstanding": 50, "deposits": 80, "geography_link": {"status": "linked"}},
        {"id": "fake-dccb-very-stale", "name": "Fake Very Stale DCCB", "state": "Rajasthan", "financial_year": "2019-20",
         "loans_outstanding": 50, "deposits": 80, "district_ids": ["fake-dist-1"]},
        {"id": "fake-dccb-zero", "name": "Fake Zero Loans DCCB", "state": "Rajasthan", "as_of": "2026-03-31",
         "loans_outstanding": "0", "deposits": "1,234.5", "geography_link": "linked"},
        {"id": "fake-dccb-nogeo", "name": "Fake Unlinked DCCB", "state": "Rajasthan", "as_of": "2026-03-31",
         "loans_outstanding": 5, "deposits": 9, "geography_link": "unlinked"},
        {"id": "fake-dccb-dup", "name": "Fake Duplicate One", "state": "Rajasthan", "as_of": "2026-03-31",
         "loans_outstanding": 5, "deposits": 9, "geography_link": "linked"},
        {"id": "FAKE-DCCB-DUP", "name": "Fake Duplicate Two", "state": " rajasthan", "as_of": "2026-03-31",
         "loans_outstanding": 5, "deposits": 9, "geography_link": "linked"},
        {"id": "fake-dccb-gujarat", "name": "Fake Out Of State", "state": "Gujarat", "as_of": "2020-03-31",
         "loans_outstanding": 0, "deposits": 9},
        {"id": "fake-dccb-nodate", "name": "Fake Undated DCCB", "as_of": "2025", "loans_outstanding": 5,
         "deposits": 9, "geography_link": "linked"},
    ]


class CensusTests(unittest.TestCase):
    def audit(self, rows=None, **kwargs):
        values = dict(max_age_days=540, reference_date="2026-12-12")
        values.update(kwargs)
        return census.audit_census(census_rows() if rows is None else rows, **values)

    def flags(self, result):
        return {entry["id"]: {f["flag"]: f["severity"] for f in entry["flags"]} for entry in result["worklist"]}

    def test_each_flag(self):
        result = self.audit()
        flags = self.flags(result)
        self.assertNotIn("fake-dccb-clean", flags)
        self.assertEqual(flags["fake-dccb-stale"], {"stale": "medium"})
        self.assertEqual(flags["fake-dccb-very-stale"], {"stale": "high"})
        self.assertEqual(flags["fake-dccb-zero"], {"zero_loans_with_deposits": "high"})
        self.assertEqual(flags["fake-dccb-nogeo"], {"missing_geography_link": "medium"})
        self.assertEqual(flags["fake-dccb-dup"], {"duplicate_id": "high"})
        self.assertEqual(flags["FAKE-DCCB-DUP"], {"duplicate_id": "high"})
        self.assertEqual(flags["fake-dccb-nodate"], {"missing_as_of": "medium", "missing_state": "low"})
        self.assertNotIn("fake-dccb-gujarat", flags)
        summary = result["summary"]
        self.assertEqual((summary["records"], summary["in_scope"], summary["out_of_scope"]), (9, 8, 1))
        self.assertEqual((summary["flagged"], summary["clean"]), (7, 1))
        self.assertEqual(result["out_of_scope_ids"], ["fake-dccb-gujarat"])
        self.assertEqual(summary["by_flag"]["duplicate_id"], 2)

    def test_worklist_is_sorted_by_severity_then_weight_then_age(self):
        order = [entry["id"] for entry in self.audit()["worklist"]]
        self.assertEqual(order, ["fake-dccb-very-stale", "fake-dccb-dup", "FAKE-DCCB-DUP", "fake-dccb-zero",
                                 "fake-dccb-nodate", "fake-dccb-stale", "fake-dccb-nogeo"])
        ranks = [entry["rank"] for entry in self.audit()["worklist"]]
        self.assertEqual(ranks, list(range(1, 8)))
        severities = [entry["severity"] for entry in self.audit()["worklist"]]
        self.assertEqual(severities, sorted(severities, key=census.SEVERITY_RANK.get))

    def test_missing_ids_amounts_and_threshold(self):
        rows = [{"name": "Fake No Id", "state": "Rajasthan", "as_of": "2026-03-31", "geography_link": "linked"}, "not-a-row"]
        flags = [{f["flag"] for f in entry["flags"]} for entry in self.audit(rows)["worklist"]]
        self.assertIn("missing_id", flags[0])
        self.assertIn("missing_amounts", flags[0])
        self.assertIn("missing_id", flags[1])
        lenient = self.flags(self.audit(max_age_days=3650))
        self.assertNotIn("fake-dccb-stale", lenient)

    def test_as_of_parsing(self):
        self.assertEqual(census.parse_as_of("2023-24"), ("2024-03-31", "financial_year_end"))
        self.assertEqual(census.parse_as_of("FY 2024-2025"), ("2025-03-31", "financial_year_end"))
        self.assertEqual(census.parse_as_of("2025-09"), ("2025-09-30", "month_end"))
        self.assertEqual(census.parse_as_of("2026-03-31T00:00:00Z"), ("2026-03-31", "date"))
        self.assertEqual(census.parse_as_of("2024"), (None, "year_only_ambiguous"))
        self.assertEqual(census.parse_as_of("2026-02-30"), (None, "unparseable"))
        self.assertEqual(census.parse_as_of(None), (None, "missing"))

    def test_extract_records(self):
        rows = census_rows()
        self.assertIs(census.extract_records(rows), rows)
        self.assertIs(census.extract_records({"records": rows}), rows)
        with self.assertRaises(ValueError):
            census.extract_records({"data": {}})

    def test_job_validation_and_hosts(self):
        inline = e2b.build("census", records=census_rows(), reference_date="2026-12-12")
        compile(inline.code, "<census>", "exec")
        self.assertEqual(inline.hosts, ())
        self.assertEqual(inline.egress, [])
        fetched = e2b.build("census", records_url="https://data.example/fake/rajasthan.json?state=RJ")
        self.assertEqual(fetched.hosts, ("data.example",))
        self.assertNotIn("records", fetched.params)
        for bad in (dict(), dict(records=census_rows(), records_url="https://data.example/x.json"),
                    dict(records_url="http://data.example/x.json"), dict(records_url="https://u:p@data.example/x"),
                    dict(records_url="https://data.example:8443/x"), dict(records_url="https://data.example/x#f"),
                    dict(records=[]), dict(records=["row"]), dict(records=census_rows(), state="Rajasthan; rm"),
                    dict(records=census_rows(), max_age_days=0), dict(records=census_rows(), max_age_days=True),
                    dict(records=census_rows(), reference_date="12/12/2026")):
            with self.assertRaises(ValueError, msg=str(bad)[:80]):
                e2b.build("census", **bad)

    def test_inline_run_executes_offline_end_to_end(self):
        envelope = e2b.run_local(e2b.build("census", records=census_rows(), reference_date="2026-12-12"))
        result = envelope["result"]
        self.assertEqual(result["schema"], census.CENSUS_SCHEMA)
        self.assertEqual(result["worklist"][0]["id"], "fake-dccb-very-stale")
        self.assertEqual(result["receipts"][0]["kind"], "inline")
        self.assertEqual(result["receipts"][0]["sha256"], census.inline_receipt(census_rows())["sha256"])
        self.assertEqual(result, {**self.audit(), "receipts": result["receipts"]})


class RegistryTests(unittest.TestCase):
    def test_all_three_jobs_are_registered_and_compile(self):
        names = {item["name"] for item in e2b.list_jobs()}
        self.assertTrue({"review_packet", "demo", "census", "bank_review"} <= names)
        for name, params in (("review_packet", {"slugs": ["fake-covered-bank"]}), ("demo", {}),
                             ("census", {"records": census_rows()})):
            job = e2b.build(name, **params)
            compile(job.code, f"<{name}>", "exec")
            self.assertEqual(job.name, name)
            self.assertTrue(job.description)

    def test_cli_show_and_json_params(self):
        import io
        from contextlib import redirect_stdout
        from financial_evidence.e2b import __main__ as cli
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["show", "census", "--param", "records=" + json.dumps(census_rows()[:2]),
                                       "--param", "reference_date=2026-12-12"]), 0)
        self.assertIn("def audit_census", out.getvalue())
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(io.StringIO()):
            target = pathlib.Path(folder) / "run.json"
            self.assertEqual(cli.main(["run", "census", "--local", "--out", str(target), "--param",
                                       "records=" + json.dumps(census_rows()), "--param", "reference_date=2026-12-12"]), 0)
            self.assertEqual(json.loads(target.read_text())["result"]["summary"]["flagged"], 7)


if __name__ == "__main__":
    unittest.main()
