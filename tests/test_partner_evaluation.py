"""The platform pilot contact must work with or without a configured mail app."""
from html.parser import HTMLParser
from pathlib import Path
import unittest
from zipfile import ZipFile
from urllib.parse import parse_qs, urlsplit


PAGE = Path(__file__).resolve().parents[1] / "docs/partners/index.html"


class PartnerPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = {}
        self.href = None
        self.label = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.label = []

    def handle_endtag(self, tag):
        if tag == "a" and self.href is not None:
            self.links["".join(self.label).strip()] = self.href
            self.href = None

    def handle_data(self, data):
        self.text.append(data)
        if self.href is not None:
            self.label.append(data)


class PartnerEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.page = PartnerPage()
        self.page.feed(PAGE.read_text(encoding="utf-8"))

    def test_pilot_inquiry_composes_mail_with_all_three_prompts(self):
        mailto = urlsplit(self.page.links["Email a 14-day pilot inquiry"])
        self.assertEqual(mailto.scheme, "mailto")
        self.assertEqual(mailto.path, "mrinal@liquilens.in")
        fields = parse_qs(mailto.query, strict_parsing=True)
        self.assertEqual(set(fields), {"subject", "body"})
        self.assertEqual(fields["subject"], ["Financial Evidence 14-day pilot inquiry"])
        self.assertEqual(
            [line.strip() for line in fields["body"][0].splitlines()],
            ["Workflow to evaluate:", "Current tools:", "Success measure:"],
        )

    def test_evaluator_can_copy_the_address_and_prompts_without_a_mail_app(self):
        text = " ".join(" ".join(self.page.text).split())
        self.assertIn("mrinal@liquilens.in", text)
        self.assertIn("workflow you want to evaluate", text)
        self.assertIn("tools you use today", text)
        self.assertIn("how you would measure success", text)

    def test_institution_pilot_composes_a_fixed_inquiry_without_watchlist_details(self):
        href = self.page.links["Email about an institution review pilot"]
        mailto = urlsplit(href)
        self.assertEqual((mailto.scheme, mailto.path), ("mailto", "mrinal@liquilens.in"))
        self.assertEqual(parse_qs(mailto.query, strict_parsing=True), {
            "subject": ["Financial Evidence 14-day covered-institution pilot inquiry"],
            "body": [
                "Workflow to evaluate: Covered-institution disclosure review\r\n"
                "Current tools: \r\nSuccess measure: "
            ],
        })
        self.assertEqual(self.page.links["Discuss an institution review pilot"], "#institution-review")
        text = " ".join(" ".join(self.page.text).split())
        self.assertIn("confidential institution names and IDs, watchlists", text)
        self.assertIn("with the subject Financial Evidence 14-day covered-institution pilot inquiry", text)

    def test_comparison_and_noninteractive_connection_link_to_the_specific_pilot(self):
        docs = PAGE.parents[1]
        for filename, label in [
            ("start/workflows.html", "Evaluate this institution review with your team"),
            ("connect/index.html", "Evaluate an institution review with your team"),
        ]:
            with self.subTest(page=filename):
                page = PartnerPage()
                page.feed((docs / filename).read_text(encoding="utf-8"))
                self.assertEqual(page.links[label], "../partners/#institution-review")

    def test_downloaded_kit_can_open_the_hosted_institution_evaluation(self):
        docs = PAGE.parents[1]
        with ZipFile(docs / "platforms/finance-platform-kit.zip") as kit:
            guide = kit.read("docs/partners/adoption.md").decode("utf-8")
        self.assertEqual(guide, (docs / "partners/adoption.md").read_text(encoding="utf-8"))
        self.assertIn(
            "[Discuss a covered-institution pilot]"
            "(https://beepboop2025.github.io/financial-evidence-skills/partners/#institution-review)",
            guide,
        )
