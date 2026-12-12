"""Offline tests for the issuer_filings sandbox job and its ratio parser.

Every disclosure text below is SYNTHETIC: the entity "example-nbfc" and all
figures (12.34, 23.45, ...) are made up for these tests. They are not any
issuer's reported figures. No E2B key or network is needed.
"""

import contextlib
import io
import json
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from financial_evidence import e2b  # noqa: E402
from financial_evidence.e2b import issuer_filings as filings_job  # noqa: E402
from financial_evidence.e2b import jobs, runner  # noqa: E402
from financial_evidence.e2b.issuer_filings import (  # noqa: E402
    parse_number,
    parse_ratio_disclosure,
    to_comparatives,
)

try:
    import pypdf  # noqa: F401
    HAVE_PYPDF = True
except ImportError:  # pragma: no cover - depends on the machine
    HAVE_PYPDF = False

SYNTHETIC_RESULTS = """\
SYNTHETIC TEST FILING - made-up figures, not any issuer's results
Standalone
Disclosures under Regulation 52(4) of the SEBI LODR Regulations
Particulars 30.09.2026 31.03.2026
Capital to risk-weighted assets ratio (CRAR) 12.34% 23.45%
CRAR - Tier I capital (%) 11.11 22.22
Gross Stage 3 assets (%) 3.21 4.32
Net Stage III assets (%) 1.23 2.34
Gross NPA ratio 5.43% 6.54%
Net NPA (%) - 0.56
Liquidity Coverage Ratio (times) 1.45 1.67
Provision coverage ratio (%) 45.67 56.78
Debt-equity ratio (times) 4.56 5.67
Net worth (Rs. in crore) 1,234.56 1,111.11
"""


def rows_by(parsed, metric):
    return [(row["period_label"], row["value"]) for row in parsed["rows"] if row["metric"] == metric]


def reasons(parsed):
    return {item["line_number"]: item["reason"] for item in parsed["unparsed"]}


def minimal_pdf(lines):
    """A one-page PDF with the given text lines (Helvetica), built by hand for offline tests."""
    def escape(text):
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    ops = ["BT", "/F1 10 Tf", "14 TL", "50 780 Td"] + [f"({escape(line)}) Tj T*" for line in lines] + ["ET"]
    stream = "\n".join(ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self, limit=-1):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def run_offline(job, responses):
    """Run the job's exact code in-process, with urlopen answering from ``responses`` (url -> bytes)."""
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append(request.full_url)
        body = responses[request.full_url]
        if isinstance(body, Exception):
            raise body
        return FakeResponse(body)

    out = io.StringIO()
    with mock.patch("urllib.request.urlopen", fake_urlopen), contextlib.redirect_stdout(out):
        exec(compile(job.code, "<issuer_filings>", "exec"), {"__name__": "__issuer_filings_job__"})
    return runner.parse_result(out.getvalue()), seen


class ParseNumberTests(unittest.TestCase):
    def test_percent_comma_bracket_and_times_forms(self):
        self.assertEqual(float(parse_number("19.50%")["value"]), 19.5)
        self.assertTrue(parse_number("19.50%")["pct"])
        self.assertEqual(float(parse_number("1,23,456.78")["value"]), 123456.78)
        self.assertEqual(float(parse_number("(0.20)")["value"]), -0.2)
        self.assertEqual(float(parse_number("(0.20%)")["value"]), -0.2)
        self.assertEqual(float(parse_number("-0.20")["value"]), -0.2)
        self.assertTrue(parse_number("1.45x")["times"])
        self.assertEqual(float(parse_number("2.10*")["value"]), 2.1)
        self.assertEqual(float(parse_number("\u22120.20")["value"]), -0.2)  # Unicode minus sign
        for missing in ("-", "NA", "N.A.", "Nil"):
            self.assertTrue(parse_number(missing)["missing"])
        for not_a_value in ("(CRAR)", "30.09.2026", "(0.20", "Stage", "31,"):
            self.assertIsNone(parse_number(not_a_value))


class ParseRatioDisclosureTests(unittest.TestCase):
    def setUp(self):
        self.parsed = parse_ratio_disclosure(SYNTHETIC_RESULTS)

    def test_current_and_prior_columns_take_the_header_dates(self):
        self.assertEqual(rows_by(self.parsed, "crar_pct"), [("30.09.2026", 12.34), ("31.03.2026", 23.45)])
        crar = [row for row in self.parsed["rows"] if row["metric"] == "crar_pct"]
        self.assertEqual([row["period_end"] for row in crar], ["2026-09-30", "2026-03-31"])
        self.assertEqual([row["column"] for row in crar], [0, 1])
        self.assertEqual(crar[0]["line_number"], 5)
        self.assertEqual(crar[0]["raw_line"], "Capital to risk-weighted assets ratio (CRAR) 12.34% 23.45%")
        self.assertEqual(crar[0]["section_scope"], "standalone")
        self.assertEqual(self.parsed["headers"], [{"line_number": 4, "columns": ["30.09.2026", "31.03.2026"]}])

    def test_without_a_header_columns_are_current_then_prior(self):
        parsed = parse_ratio_disclosure("Gross NPA ratio 5.43 6.54\nNet NPA ratio 0.12%")
        self.assertEqual(rows_by(parsed, "gnpa_pct"), [("current", 5.43), ("prior", 6.54)])
        self.assertEqual(rows_by(parsed, "nnpa_pct"), [("current", 0.12)])
        self.assertIsNone(parsed["rows"][0]["period_end"])

    def test_period_hint_labels_columns_when_the_text_has_no_header(self):
        parsed = parse_ratio_disclosure("Gross NPA ratio 5.43 6.54",
                                        period_hint={"current": "2026-09-30", "prior": "2025-09-30"})
        self.assertEqual([(row["period_label"], row["period_end"]) for row in parsed["rows"]],
                         [("current", "2026-09-30"), ("prior", "2025-09-30")])
        listed = parse_ratio_disclosure("Gross NPA ratio 5.43 6.54", period_hint=["Q2 FY27", "Q2 FY26"])
        self.assertEqual(rows_by(listed, "gnpa_pct"), [("Q2 FY27", 5.43), ("Q2 FY26", 6.54)])

    def test_stage3_and_npa_names_map_to_different_metrics(self):
        self.assertEqual(rows_by(self.parsed, "gross_stage3_pct"), [("30.09.2026", 3.21), ("31.03.2026", 4.32)])
        self.assertEqual(rows_by(self.parsed, "net_stage3_pct"), [("30.09.2026", 1.23), ("31.03.2026", 2.34)])
        self.assertEqual(rows_by(self.parsed, "gnpa_pct"), [("30.09.2026", 5.43), ("31.03.2026", 6.54)])
        short = parse_ratio_disclosure("GS3 (%) 3.21 4.32\nNS3 (%) 1.23 2.34\nGNPA 5.43 6.54\nNNPA 0.12 0.23\n"
                                       "Gross Stage 3 3.33 4.44")
        self.assertEqual(rows_by(short, "gross_stage3_pct"), [("current", 3.21), ("prior", 4.32),
                                                               ("current", 3.33), ("prior", 4.44)])
        self.assertEqual(rows_by(short, "net_stage3_pct"), [("current", 1.23), ("prior", 2.34)])
        self.assertEqual(rows_by(short, "gnpa_pct"), [("current", 5.43), ("prior", 6.54)])
        self.assertEqual(rows_by(short, "nnpa_pct"), [("current", 0.12), ("prior", 0.23)])

    def test_unclear_stage3_or_npa_names_are_reported_not_guessed(self):
        parsed = parse_ratio_disclosure("Stage 3 assets (%) 3.21 4.32\nNPA ratio 1.11 2.22\n"
                                        "Gross Stage 3 / Gross NPA (%) 3.21 4.32")
        self.assertEqual(parsed["rows"], [])
        self.assertEqual(reasons(parsed), {1: "stage3_gross_or_net_unclear", 2: "npa_gross_or_net_unclear",
                                           3: "multiple_metrics"})
        self.assertEqual(sorted(parsed["unparsed"][2]["candidates"]), ["gnpa_pct", "gross_stage3_pct"])

    def test_lcr_as_percent_or_as_a_clearly_marked_multiple(self):
        self.assertEqual(rows_by(self.parsed, "lcr_pct"), [("30.09.2026", 145.0), ("31.03.2026", 167.0)])
        lcr = [row for row in self.parsed["rows"] if row["metric"] == "lcr_pct"]
        self.assertEqual({row["converted_from"] for row in lcr}, {"times"})
        parsed = parse_ratio_disclosure("Liquidity coverage ratio 145.67% 156.78%\nLCR 1.23x 1.34x\n"
                                        "Liquidity Coverage Ratio 1.45 1.67")
        self.assertEqual(rows_by(parsed, "lcr_pct"), [("current", 145.67), ("prior", 156.78),
                                                       ("current", 123.0), ("prior", 134.0)])
        self.assertEqual(reasons(parsed), {3: "lcr_unit_ambiguous"})

    def test_times_on_a_percent_metric_or_mixed_units_are_reported(self):
        parsed = parse_ratio_disclosure("Gross NPA ratio (times) 0.05 0.06\nLCR 1.23x 1.34")
        self.assertEqual(parsed["rows"], [])
        self.assertEqual(reasons(parsed), {1: "times_unit_on_pct_metric", 2: "mixed_units"})

    def test_unknown_lines_are_ignored_and_doubtful_ones_reported(self):
        metrics = {row["metric"] for row in self.parsed["rows"]}
        self.assertNotIn("Debt-equity", json.dumps(self.parsed["rows"]))
        self.assertNotIn("Tier", json.dumps(self.parsed["rows"]))
        self.assertEqual(metrics, {"crar_pct", "gross_stage3_pct", "net_stage3_pct", "gnpa_pct", "nnpa_pct",
                                   "lcr_pct", "pcr_pct"})
        # Net NPA has no current figure ("-"): the prior column is kept and the line is still reported.
        self.assertEqual(rows_by(self.parsed, "nnpa_pct"), [("31.03.2026", 0.56)])
        self.assertEqual(reasons(self.parsed), {10: "missing_value"})

    def test_amounts_ranges_and_negative_ratios_are_not_read_as_ratios(self):
        text = ("Gross Stage 3 assets (Rs. in crore) 1,234.56 1,111.11\n"
                "Net NPA (\u20b9 crore) 123.45 111.11\n"
                "Gross NPA ratio 123.45 6.54\n"
                "Provision coverage ratio (%) 45.67 (5.00)\n"
                "Gross NPA ratio improved to 5.43% from 6.54% a year earlier.\n"
                "Gross NPA ratio 1.11 2.22 3.33\n")
        parsed = parse_ratio_disclosure(text)
        self.assertEqual(parsed["rows"], [])
        self.assertEqual(reasons(parsed), {1: "amount_not_ratio", 2: "amount_not_ratio",
                                           3: "value_out_of_pct_range", 4: "negative_ratio",
                                           5: "values_not_in_columns", 6: "too_many_values_without_header"})

    def test_change_columns_are_dropped_and_mismatched_lines_reported(self):
        text = ("Particulars Q2 FY27 Q2 FY26 Change\n"
                "Gross Stage 3 (%) 3.21 4.32 (1.11)\n"
                "Net Stage 3 (%) 1.23 2.34\n")
        parsed = parse_ratio_disclosure(text)
        self.assertEqual(rows_by(parsed, "gross_stage3_pct"), [("Q2 FY27", 3.21), ("Q2 FY26", 4.32)])
        self.assertEqual(reasons(parsed), {3: "column_count_mismatch"})

    def test_label_and_values_split_across_lines(self):
        parsed = parse_ratio_disclosure("Capital to risk-weighted assets ratio\n12.34% 23.45%")
        self.assertEqual(rows_by(parsed, "crar_pct"), [("current", 12.34), ("prior", 23.45)])
        self.assertEqual(parsed["rows"][0]["line_number"], 1)
        unclear = parse_ratio_disclosure("Stage 3 assets (%)\n3.21 4.32")
        self.assertEqual(unclear["rows"], [])
        self.assertEqual(unclear["unparsed"][0]["raw_line"], "Stage 3 assets (%) 3.21 4.32")
        self.assertEqual(reasons(unclear), {1: "stage3_gross_or_net_unclear"})

    def test_prose_that_mentions_dates_is_not_a_header(self):
        text = ("The company reported results for the quarter ended 30.09.2026 compared with "
                "the quarter ended 30.09.2025 and discussed outlook with investors.\n"
                "Gross NPA ratio 5.43 6.54\n")
        parsed = parse_ratio_disclosure(text)
        self.assertEqual(parsed["headers"], [])
        self.assertEqual(rows_by(parsed, "gnpa_pct"), [("current", 5.43), ("prior", 6.54)])

    def test_empty_text(self):
        self.assertEqual(parse_ratio_disclosure("")["rows"], [])
        self.assertEqual(parse_ratio_disclosure(None)["unparsed"], [])


class ComparativesTests(unittest.TestCase):
    source = {"url": "https://filings.example.com/q2.pdf", "sha256": "ab" * 32,
              "retrieved_utc": "2026-12-12T00:00:00+00:00", "bytes": 10}

    def test_records_carry_scope_period_and_receipt(self):
        rows = parse_ratio_disclosure(SYNTHETIC_RESULTS)["rows"]
        records = to_comparatives(rows, "example-nbfc", "standalone", source=self.source)
        self.assertEqual(len(records), len(rows))
        first = records[0]
        self.assertEqual(first["entity"], "example-nbfc")
        self.assertEqual(first["metric"], "crar_pct")
        self.assertEqual(first["period_end"], "2026-09-30")
        self.assertEqual(first["unit"], "pct")
        self.assertEqual(first["statement_scope"], "standalone")
        self.assertEqual(first["review_status"], "unreviewed")
        self.assertEqual(first["source"], {"url": self.source["url"], "sha256": self.source["sha256"],
                                           "retrieved_utc": self.source["retrieved_utc"]})
        json.dumps(records)

    def test_rows_under_the_other_scope_heading_are_left_out(self):
        text = ("Standalone\nGross NPA ratio 1.11 2.22\nConsolidated\nGross NPA ratio 3.33 4.44\n")
        rows = parse_ratio_disclosure(text)["rows"]
        consolidated = to_comparatives(rows, "example-nbfc", "consolidated")
        self.assertEqual([record["value"] for record in consolidated], [3.33, 4.44])
        self.assertEqual(consolidated[0]["source"], {"url": None, "sha256": None, "retrieved_utc": None})

    def test_repeats_collapse_and_conflicts_are_marked(self):
        rows = parse_ratio_disclosure("Gross NPA ratio 1.11 2.22\nGross NPA ratio 1.11 2.22\n"
                                      "Gross NPA ratio 9.99 2.22\n")["rows"]
        records = to_comparatives(rows, "example-nbfc", "standalone")
        self.assertEqual([(r["period_label"], r["value"], r.get("conflict", False)) for r in records],
                         [("current", 1.11, True), ("prior", 2.22, False), ("current", 9.99, True)])

    def test_bad_scope_or_entity(self):
        with self.assertRaises(ValueError):
            to_comparatives([], "example-nbfc", "group")
        with self.assertRaises(ValueError):
            to_comparatives([], "Example NBFC", "standalone")


class ManifestTests(unittest.TestCase):
    def test_manifest_lists_the_three_issuers_without_invented_sources(self):
        manifest = filings_job.load_manifest()
        issuers = filings_job.issuers_by_slug()
        self.assertEqual(sorted(issuers), ["hdb-financial-services", "northern-arc-capital", "sbfc-finance"])
        for slug, item in issuers.items():
            self.assertIsNone(item["source_url"], slug)
            self.assertEqual(item["status"], "needs_source", slug)
            self.assertIn(item["statement_scope"], ("standalone", "consolidated"))
        text = json.dumps(manifest)
        for marker in ("http://", "https://", "www.", ".pdf", ".htm"):
            self.assertNotIn(marker, text)
        self.assertEqual(set(manifest["metrics"]), set(filings_job.METRICS))

    def test_only_the_supplied_identifiers_are_filled(self):
        issuers = filings_job.issuers_by_slug()
        hdb = issuers["hdb-financial-services"]
        self.assertEqual(hdb["cin"], "U65993GJ2007PLC051028")
        self.assertEqual(hdb["lei"], "335800WLGF5TDN2DEO63")
        self.assertEqual(hdb["ontology_id"], "inst:in/rbi/hdb-financial-services-limited")
        for slug in ("sbfc-finance", "northern-arc-capital"):
            self.assertIsNone(issuers[slug]["cin"])
            self.assertIsNone(issuers[slug]["lei"])
            self.assertIsNone(issuers[slug]["ontology_id"])
            self.assertEqual(issuers[slug]["statement_scope"], "consolidated")

    def test_manifest_ships_inside_the_package(self):
        package = pathlib.Path(filings_job.__file__).resolve().parent
        self.assertTrue((package / "data" / "issuer_manifest.json").is_file())


class IssuerFilingsJobTests(unittest.TestCase):
    pdf_url = "https://filings.example.com/results/q2.pdf"
    html_url = "https://disclosures.example.org/q2-results.html"

    def test_job_is_registered_builds_and_compiles(self):
        self.assertIn("issuer_filings", [item["name"] for item in e2b.list_jobs()])
        self.assertEqual(jobs.get("issuer_filings").params, {"filings": "json"})
        job = e2b.build("issuer_filings", filings=[
            {"entity": "hdb-financial-services", "url": self.pdf_url, "scope": "standalone"},
            {"entity": "sbfc-finance", "url": self.html_url},
        ])
        compile(job.code, "<issuer_filings>", "exec")
        self.assertEqual(job.hosts, ("disclosures.example.org", "filings.example.com"))
        self.assertEqual(job.packages, (filings_job.PYPDF_PIN,))
        self.assertRegex(filings_job.PYPDF_PIN, r"^pypdf==\d+\.\d+\.\d+$")
        self.assertIn("pypi.org", job.egress)
        self.assertEqual(job.params["filings"][1]["scope"], "consolidated")  # from the manifest
        self.assertEqual(job.params["issuers"]["hdb-financial-services"]["cin"], "U65993GJ2007PLC051028")
        self.assertIn(filings_job.parser_source().strip()[:60], job.code)

    def test_html_only_jobs_install_nothing(self):
        job = e2b.build("issuer_filings", filings=[{"entity": "example-nbfc", "url": self.html_url,
                                                    "scope": "consolidated"}])
        self.assertEqual(job.packages, ())
        self.assertEqual(job.egress, ["disclosures.example.org"])

    def test_bad_filings_never_become_code(self):
        good = {"entity": "example-nbfc", "url": self.pdf_url, "scope": "standalone"}
        bad_cases = [
            [], "not json", [dict(good, url="http://filings.example.com/q2.pdf")],
            [dict(good, url="https://user:pw@filings.example.com/q2.pdf")],
            [dict(good, url="https://filings.example.com:8443/q2.pdf")],
            [dict(good, url="https://127.0.0.1/q2.pdf")], [dict(good, url="https://filings.example.com/q 2.pdf")],
            [dict(good, scope="group")], [dict(good, entity="../etc")],
            [dict(good, entity="example-nbfc", scope=None)],
            [dict(good, url="https://filings.example.com/download?id=1")],
            [dict(good, format="xlsx")], [dict(good, extra=1)],
            [dict(good, period_hint={"current": "2026-02-30"})], [dict(good, period_hint=["x" * 41])],
            [dict(good, url=f"https://filings.example.com/{index}.pdf") for index in range(13)],
        ]
        for bad in bad_cases:
            with self.subTest(bad=str(bad)[:80]), self.assertRaises(ValueError):
                e2b.build("issuer_filings", filings=bad)

    def test_format_can_be_declared_and_duplicates_collapse(self):
        url = "https://filings.example.com/download?id=1"
        job = e2b.build("issuer_filings", filings=json.dumps([
            {"entity": "example-nbfc", "url": url, "scope": "standalone", "format": "pdf",
             "period_hint": {"current": "2026-09-30", "prior": "2026-03-31"}},
            {"entity": "Example-NBFC", "url": url, "scope": "standalone", "format": "pdf"},
        ]))
        self.assertEqual(len(job.params["filings"]), 1)
        self.assertEqual(job.params["filings"][0]["period_hint"], {"current": "2026-09-30", "prior": "2026-03-31"})

    def test_cli_show_prints_the_issuer_job(self):
        from financial_evidence.e2b import __main__ as cli
        out = io.StringIO()
        param = "filings=" + json.dumps([{"entity": "example-nbfc", "url": self.html_url, "scope": "standalone"}])
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["show", "issuer_filings", "--param", param]), 0)
        self.assertIn("def parse_ratio_disclosure", out.getvalue())

    def test_job_code_reads_html_and_emits_rows_with_receipts(self):
        html = (b"<html><head><style>td{}</style><script>var x = '12.34%';</script></head><body>"
                b"<p>SYNTHETIC TEST FILING</p><h3>Standalone</h3><table>"
                b"<tr><th>Particulars</th><th>30.09.2026</th><th>31.03.2026</th></tr>"
                b"<tr><td>Capital to risk-weighted assets ratio (CRAR)</td><td>12.34%</td><td>23.45%</td></tr>"
                b"<tr><td>Gross Stage 3 assets (%)</td><td>3.21&nbsp;</td><td>4.32</td></tr>"
                b"<tr><td>NPA ratio</td><td>1.11</td><td>2.22</td></tr>"
                b"</table></body></html>")
        job = e2b.build("issuer_filings", filings=[{"entity": "example-nbfc", "url": self.html_url,
                                                    "scope": "standalone"}])
        result, seen = run_offline(job, {self.html_url: html})
        self.assertEqual(seen, [self.html_url])
        filing = result["filings"][0]
        self.assertEqual(filing["status"], "ok")
        self.assertEqual(filing["receipt"]["sha256"], __import__("hashlib").sha256(html).hexdigest())
        self.assertEqual([(r["metric"], r["period_end"], r["value"]) for r in result["comparatives"]], [
            ("crar_pct", "2026-09-30", 12.34), ("crar_pct", "2026-03-31", 23.45),
            ("gross_stage3_pct", "2026-09-30", 3.21), ("gross_stage3_pct", "2026-03-31", 4.32)])
        self.assertEqual(result["comparatives"][0]["source"]["url"], self.html_url)
        self.assertEqual([item["reason"] for item in filing["unparsed"]], ["npa_gross_or_net_unclear"])
        self.assertEqual(result["summary"], {"filings": 1, "ok": 1, "records": 4, "conflicts": 0,
                                             "unparsed_lines": 1})
        self.assertEqual(result["review_status"], "unreviewed")

    @unittest.skipUnless(HAVE_PYPDF, "pypdf is not installed here")
    def test_job_code_reads_a_pdf(self):
        pdf = minimal_pdf(["SYNTHETIC TEST FILING", "Particulars 30.09.2026 31.03.2026",
                           "Liquidity Coverage Ratio (%) 145.67 156.78",
                           "Net NPA ratio 0.12% 0.23%"])
        job = e2b.build("issuer_filings", filings=[{"entity": "example-nbfc", "url": self.pdf_url,
                                                    "scope": "consolidated"}])
        result, _ = run_offline(job, {self.pdf_url: pdf})
        filing = result["filings"][0]
        self.assertEqual(filing["status"], "ok")
        self.assertEqual(filing["pages"], 1)
        self.assertEqual([(r["metric"], r["value"]) for r in result["comparatives"]],
                         [("lcr_pct", 145.67), ("lcr_pct", 156.78), ("nnpa_pct", 0.12), ("nnpa_pct", 0.23)])

    def test_failures_stay_visible(self):
        from urllib.error import HTTPError
        other = "https://filings.example.com/other.html"
        job = e2b.build("issuer_filings", filings=[
            {"entity": "example-nbfc", "url": self.html_url, "scope": "standalone"},
            {"entity": "example-nbfc", "url": self.pdf_url, "scope": "standalone"},
            {"entity": "example-nbfc", "url": other, "scope": "standalone"},
        ])
        responses = {
            self.html_url: HTTPError(self.html_url, 403, "Forbidden", {}, None),
            self.pdf_url: b"<html>not a pdf</html>",
            other: b"%PDF-1.4 pretend",
        }
        result, _ = run_offline(job, responses)
        statuses = [(item["status"], item["error"], item["http_status"]) for item in result["filings"]]
        self.assertEqual(statuses, [("unavailable", "HTTPError", 403), ("unavailable", "ValueError", None),
                                    ("unavailable", "ValueError", None)])
        self.assertIn("declare format pdf", result["filings"][2]["detail"])
        self.assertEqual(result["comparatives"], [])

    def test_an_html_page_without_ratios_is_not_an_error(self):
        job = e2b.build("issuer_filings", filings=[{"entity": "example-nbfc", "url": self.html_url,
                                                    "scope": "standalone"}])
        result, _ = run_offline(job, {self.html_url: b"<html><body><p>Board meeting notice</p></body></html>"})
        self.assertEqual(result["filings"][0]["status"], "no_ratio_rows")

    def test_parser_source_has_no_future_import(self):
        source = filings_job.parser_source()
        self.assertNotIn("from __future__", source)
        compile(source, "issuer_parsing.py", "exec")


if __name__ == "__main__":
    unittest.main()
