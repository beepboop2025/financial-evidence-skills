"""The platform pilot contact must work with or without a configured mail app."""
from html.parser import HTMLParser
from pathlib import Path
import unittest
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
