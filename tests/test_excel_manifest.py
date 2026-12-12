import importlib.util
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("excel_build", ROOT / "scripts/build_excel_office_addin.py")
BUILD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUILD)
NS = {"app": "http://schemas.microsoft.com/office/appforoffice/1.1"}


class VerificationManifestTests(unittest.TestCase):
    def setUp(self):
        self.source = (ROOT / "docs/office/excel/manifest.xml").read_bytes()

    def test_verification_is_separate_and_preserves_production_capabilities(self):
        data = BUILD.operator_manifest(self.source)
        production, verification = ET.fromstring(self.source), ET.fromstring(data)
        self.assertNotEqual(production.findtext("app:Id", namespaces=NS),
                            verification.findtext("app:Id", namespaces=NS))
        for name in ("Version", "Permissions", "Hosts", "Requirements", "AppDomains"):
            self.assertEqual(ET.tostring(production.find("app:" + name, NS)),
                             ET.tostring(verification.find("app:" + name, NS)))
        self.assertEqual(data.count(b"?operator=1"), 2)
        self.assertNotIn(b"operator=1", self.source)
        self.assertEqual(data, BUILD.operator_manifest(self.source))

    def test_divergent_ribbon_location_cannot_silently_send_real_traffic(self):
        bad = self.source.replace(b'id="Review.TaskpaneUrl" DefaultValue="https:',
                                  b'id="Review.TaskpaneUrl" DefaultValue="http:')
        with self.assertRaises(ValueError):
            BUILD.operator_manifest(bad)

    def test_preexisting_query_is_rejected(self):
        bad = self.source.replace(b'/office/excel/taskpane"', b'/office/excel/taskpane?unexpected=1"')
        self.assertNotEqual(bad, self.source)
        with self.assertRaises(ValueError):
            BUILD.operator_manifest(bad)

    def test_unrecognized_id_format_cannot_reuse_production_identity(self):
        with self.assertRaises(ValueError):
            BUILD.operator_manifest(self.source.replace(b"<Id>", b"<Id >"))


class ProductionHostingTests(unittest.TestCase):
    """Version 1.0.3.0 moved the task pane from GitHub Pages to the publisher's own domain."""

    BASE = "https://liquilens.in/office/excel/"

    def setUp(self):
        self.root = ET.fromstring((ROOT / "docs/office/excel/manifest.xml").read_bytes())

    def test_every_hosted_url_is_on_the_publisher_domain(self):
        urls = [element.attrib["DefaultValue"] for element in self.root.iter()
                if element.attrib.get("DefaultValue", "").startswith("http")]
        self.assertGreaterEqual(len(urls), 9)
        for url in urls:
            self.assertTrue(url.startswith(self.BASE), url)
        bt = "{http://schemas.microsoft.com/office/officeappbasictypes/1.0}"
        ribbon = next(element for element in self.root.iter(bt + "Url") if element.attrib.get("id") == "Review.TaskpaneUrl")
        self.assertEqual(self.root.find("app:DefaultSettings/app:SourceLocation", NS).attrib["DefaultValue"], self.BASE + "taskpane")
        self.assertEqual(ribbon.attrib["DefaultValue"], self.BASE + "taskpane")
        self.assertEqual(self.root.find("app:SupportUrl", NS).attrib["DefaultValue"], self.BASE + "support/")
        self.assertEqual([domain.text for domain in self.root.findall("app:AppDomains/app:AppDomain", NS)], ["https://liquilens.in"])

    def test_moving_the_host_advanced_the_cached_manifest_identity(self):
        version = tuple(int(part) for part in self.root.findtext("app:Version", namespaces=NS).split("."))
        self.assertGreater(version, (1, 0, 2, 0))

    def test_task_pane_policy_links_resolve_on_the_publisher_domain(self):
        page = (ROOT / "docs/office/excel/taskpane.html").read_text(encoding="utf-8")
        for url in (self.BASE + "privacy/", self.BASE + "support/", "https://liquilens.in/financial-evidence/terms/"):
            self.assertIn(f'href="{url}"', page)
        self.assertNotIn('href="../', page)
        self.assertNotIn('href="./privacy.html"', page)


class RequirementSetTests(unittest.TestCase):
    """The manifest must declare every Excel API set the add-in code calls.

    Store review tests every host that supports the declared set, so a
    declared minimum below the APIs used fails on those hosts.
    """

    # Excel API members used by the add-in that are newer than ExcelApi 1.1.
    NEWER_THAN_1_1 = {"columnWidth": (1, 2), "rowHeight": (1, 2)}

    def setUp(self):
        self.root = ET.fromstring((ROOT / "docs/office/excel/manifest.xml").read_bytes())
        self.code = "".join((ROOT / "docs/office/excel" / name).read_text(encoding="utf-8")
                            for name in ("insert.js", "taskpane.js"))

    def declared(self):
        found = self.root.find("app:Requirements/app:Sets/app:Set[@Name='ExcelApi']", NS)
        return tuple(int(part) for part in found.attrib["MinVersion"].split("."))

    def test_declared_set_covers_every_newer_api_in_use(self):
        needed = max([v for name, v in self.NEWER_THAN_1_1.items() if name in self.code] or [(1, 1)])
        self.assertGreaterEqual(self.declared(), needed)

    def test_runtime_check_matches_the_declared_set(self):
        version = ".".join(str(part) for part in self.declared())
        self.assertIn(f"isSetSupported('ExcelApi','{version}')", self.code)

    def test_resubmission_advanced_the_manifest_version(self):
        version = tuple(int(part) for part in self.root.findtext("app:Version", namespaces=NS).split("."))
        self.assertGreater(version, (1, 0, 3, 0))


if __name__ == "__main__":
    unittest.main()


class HostedOfficeJsTests(unittest.TestCase):
    CURRENT = "https://officeapis.public.onecdn.static.microsoft/1/office.js"
    LEGACY = "appsforoffice.microsoft.com"

    def test_task_pane_loads_the_current_microsoft_hosted_office_js(self):
        page = (ROOT / "docs/office/excel/taskpane.html").read_text()
        self.assertIn(f'<script src="{self.CURRENT}"></script>', page)
        self.assertNotIn(self.LEGACY, page)

    def test_no_shipped_or_test_file_points_at_the_legacy_endpoint(self):
        for path in ["docs/office/excel/taskpane.html", "docs/office/excel/taskpane.js",
                     "docs/office/excel/insert.js", "scripts/verify_excel_taskpane.py",
                     "docs/office/marketplaces/microsoft-reviewer.md"]:
            self.assertNotIn(self.LEGACY, (ROOT / path).read_text(), path)
