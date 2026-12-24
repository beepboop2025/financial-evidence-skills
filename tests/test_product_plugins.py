import copy
import datetime
import importlib.util
import io
import json
from pathlib import Path
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def script(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = script("product_plugins", "scripts/build_product_plugins.py")
snapshot_counts = script("snapshot_listing_counts", "scripts/snapshot_listing_counts.py")


class ProductPluginTests(unittest.TestCase):
    def test_every_published_connection_has_one_plugin(self):
        connections = json.loads((ROOT / "docs/connect/native-connections.json").read_text())
        required = {p["id"] for p in connections["products"]}
        for path in (".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json"):
            catalog = json.loads((ROOT / path).read_text())
            names = [p["name"] for p in catalog["plugins"]]
            self.assertEqual(len(names), len(set(names)))
            self.assertEqual(set(names), required | {"market-brief"})

    def test_downloads_resolve_all_runtime_files_and_exact_endpoints(self):
        catalog = json.loads((ROOT / "docs/plugins/catalog.json").read_text())
        for product in catalog["products"]:
            for platform, download in product["downloads"].items():
                data = (ROOT / "docs/plugins" / download["url"]).read_bytes()
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    names = archive.namelist()
                    self.assertEqual(len(names), len(set(names)))
                    self.assertFalse(any(Path(n).is_absolute() or ".." in Path(n).parts for n in names))
                    self.assertIn(f"skills/{product['id']}/SKILL.md", names)
                    self.assertIn("LICENSE", names)
                    if platform == "openai":
                        plugin = json.loads(archive.read(".codex-plugin/plugin.json"))
                        self.assertEqual(plugin["name"], product["id"])
                        for key in ("logo", "composerIcon"):
                            self.assertIn(plugin["interface"][key].removeprefix("./"), names)
                        mcp = json.loads(archive.read(plugin["mcpServers"].removeprefix("./")))
                        self.assertEqual(mcp, {"mcpServers": {product["id"]: {"type": "http", "url": product["mcp_url"]}}})
                    else:
                        manifest = json.loads(archive.read("gemini-extension.json"))
                        self.assertEqual(set(manifest["mcpServers"]), {product["id"]})
                        server = manifest["mcpServers"][product["id"]]
                        self.assertEqual(server["httpUrl"], product["mcp_url"])
                        self.assertNotIn("trust", server)

    def test_catalog_paths_resolve_without_cross_plugin_dependencies(self):
        catalog = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text())
        for entry in catalog["plugins"][2:]:
            root = ROOT / entry["source"]["path"]
            plugin = json.loads((root / ".codex-plugin/plugin.json").read_text())
            self.assertEqual(plugin["name"], entry["name"])
            self.assertTrue((root / plugin["mcpServers"]).is_file())
            self.assertTrue((root / plugin["skills"]).is_dir())
            self.assertFalse(any(p.is_symlink() for p in root.rglob("*")))

    def test_generated_files_are_reproducible(self):
        for name, expected in builder.build().items():
            self.assertEqual((ROOT / name).read_bytes(), expected, name)

    def test_review_cases_match_discovered_tools_and_packaged_manifests(self):
        metadata = json.loads((ROOT / "integrations/openai/product-review.json").read_text())["products"]
        inventory = {row["id"]: row for row in json.loads(
            (ROOT / "docs/plugins/review-tool-inventory-20261028.json").read_text()
        )["products"]}
        for slug in metadata:
            item = builder.review_metadata(slug, metadata, inventory)
            manifest = json.loads((ROOT / f"plugins/{slug}/.codex-plugin/plugin.json").read_text())
            expected = ("1.0.6" if slug == "liquilens" else "1.0.5" if slug in {"seiche", "undertow"}
                        else "1.0.3" if slug in {"palimpsest", "narcoscope", "noisefloor", "riptide"} else "1.0.2")
            self.assertEqual(manifest["version"], expected)
            self.assertEqual(manifest["interface"]["defaultPrompt"], item["defaultPrompt"])
            review = manifest["extensions"]["com.openai"]["review"]
            self.assertEqual(review["test_cases"], {"positive": item["positive"], "negative": item["negative"]})
            self.assertFalse(review["commerce"])
            self.assertNotIn("demo_recording_url", review)
            self.assertNotIn("review", manifest["interface"])

    def test_palimpsest_rights_action_matches_both_distribution_contracts(self):
        root = ROOT / "plugins/palimpsest"
        plugin = json.loads((root / ".codex-plugin/plugin.json").read_text())
        cases = plugin["extensions"]["com.openai"]["review"]["test_cases"]["positive"]
        self.assertEqual(cases[1]["tools_triggered"], "inspect_economic_publication_rights")
        self.assertIn("without arguments", cases[1]["expected_behavior"])
        gemini = json.loads((root / "gemini-extension.json").read_text())
        advertised = gemini["mcpServers"]["palimpsest"]["includeTools"]
        self.assertIn("inspect_economic_publication_rights", advertised)
        self.assertNotIn("query_economic_observations", advertised)
        skill = (root / "skills/palimpsest/SKILL.md").read_text()
        self.assertIn("inspect_economic_publication_rights", skill)
        self.assertIn("no arguments", skill)

    def test_seiche_package_exposes_only_current_research_tools(self):
        root = ROOT / "plugins/seiche"
        manifest = json.loads((root / "gemini-extension.json").read_text())
        self.assertEqual(len(manifest["mcpServers"]["seiche"]["includeTools"]), 8)
        advertised = set(manifest["mcpServers"]["seiche"]["includeTools"])
        self.assertEqual(advertised, {
            "source_rights_status", "money_market_context", "market_workbench",
            "world_markets_context", "gift_city_context", "gold_inventory_carry",
            "research_network", "data_health",
        })
        skill = (root / "skills/seiche/SKILL.md").read_text()
        self.assertIn("source_rights_status", skill)
        self.assertIn("Legacy forecasts, backtests and derived views are unavailable, except the research-only "
                      "Funding Pop block in the money_market_context summary; quote its label with its numbers.", skill)

    def test_listing_text_matches_the_1_december_2026_live_verification(self):
        def manifest(slug):
            return json.loads((ROOT / f"plugins/{slug}/.codex-plugin/plugin.json").read_text())

        def listing(slug):
            plugin = manifest(slug)
            return [plugin["description"], plugin["interface"]["longDescription"],
                    (ROOT / f"plugins/{slug}/skills/{slug}/SKILL.md").read_text(),
                    (ROOT / f"plugins/{slug}/README.md").read_text()]

        def positive(slug):
            return manifest(slug)["extensions"]["com.openai"]["review"]["test_cases"]["positive"]

        for text in listing("liquilens"):
            self.assertIn("with each figure's filing period and publication date.", text)
            self.assertNotIn("source document", text)
            self.assertNotIn("read twice", text)
        cases = positive("liquilens")
        self.assertIn("with dates and source attribution;", cases[3]["expected_behavior"])
        self.assertIn("identifiers (CIN, register class and layer);", cases[4]["expected_behavior"])

        for text in listing("undertow"):
            self.assertIn("see realised market-depth collapses and venue concentration,", text)
            self.assertNotIn("consensus price", text)
            self.assertIn("A PARTIAL reading means no score is published yet, because history is short or a "
                          "replay check has not passed; it is never a calm reading.", text)
        self.assertEqual(manifest("undertow")["interface"]["defaultPrompt"][2],
                         "Check venue concentration and the sealed record of past calls before a liquidity review.")
        sealed = positive("undertow")[4]
        self.assertEqual((sealed["prompt"], sealed["tools_triggered"]),
                         ("Show Undertow's sealed record of past calls, including misses.", "sealed_record"))

        for text in listing("seiche"):
            self.assertIn("except Funding Pop, which the funding summary shows as a research-only reading "
                          "with its published skill.", text)
        cases = positive("seiche")
        self.assertTrue(cases[0]["expected_behavior"].endswith(
            "Identify Funding Pop as the one research-only legacy reading."))
        self.assertEqual(cases[3]["tools_triggered"], "data_health")

        dashes = "[" + chr(0x2013) + chr(0x2014) + "]"
        for slug in ("liquilens", "undertow", "seiche"):
            plugin = manifest(slug)
            self.assertEqual(plugin["extensions"]["com.openai"]["publication"]["countries"], [])
            for text in listing(slug) + [json.dumps(plugin, ensure_ascii=False)]:
                self.assertNotRegex(text, dashes)
                self.assertNotRegex(text, r"(?i)\bpredicts?\b|RBI approved|\bpartner|backed by")

    def test_listing_counts_come_from_a_dated_reading(self):
        """The listing said 58 banks for three weeks after the service held more: no count is typed any more."""
        review = json.loads((ROOT / "integrations/openai/product-review.json").read_text())["products"]
        coverage = review["liquilens"]["coverage"]
        day = datetime.date.fromisoformat(coverage["read_on"])
        plugin = json.loads((ROOT / "plugins/liquilens/.codex-plugin/plugin.json").read_text())
        for text in (plugin["description"], plugin["interface"]["longDescription"],
                     (ROOT / "plugins/liquilens/skills/liquilens/SKILL.md").read_text(),
                     (ROOT / "plugins/liquilens/README.md").read_text()):
            self.assertIn(f"On {day.day} {day:%B %Y} LiquiLens held reviewed filings for {coverage['banks']} banks,", text)
            self.assertIn(f"and for {coverage['non_bank_lenders']} non-bank lenders", text)
            self.assertNotRegex(text, r"\{\w+\}")
        for slug, item in review.items():
            with self.subTest(slug):
                self.assertNotRegex(item["longDescription"], r"\b\d[\d,]*\+? (?:[a-z-]+ )?(?:banks|lenders|institutions|tools)\b")
        broken = dict(review["liquilens"], longDescription="LiquiLens reviews {banks} banks.")
        with self.assertRaisesRegex(ValueError, "read_on once"):
            builder.listing_text("liquilens", broken)
        with self.assertRaisesRegex(ValueError, "without a reading"):
            builder.listing_text("seiche", {"longDescription": "Holds {banks} banks."})

    def test_each_institution_counts_once_and_a_historical_record_not_at_all(self):
        def row(number, kind, status="observed", same_as=None):
            return {"id": f"record-{number}", "institution_type": kind, "evidence_status": status,
                    "ontology_id": same_as and "inst:in/rbi/" + same_as}
        rows = [row(1, "sfb", same_as="one"), row(2, "ucb"), row(3, "bank", "historical"),
                row(4, "nbfc", same_as="two"), row(5, "hfc", "observed_subset", "two"), row(6, "mfi", "stale")]
        self.assertEqual(snapshot_counts.count(rows), {"banks": 2, "non_bank_lenders": 2})
        with self.assertRaisesRegex(SystemExit, "Unknown kinds"):
            snapshot_counts.count([row(7, "exchange")])

        def page(offset):
            return {"rows": rows[offset:offset + 4], "next_offset": 4 if offset == 0 else None, "total_matching": len(rows)}
        self.assertEqual([item["id"] for item in snapshot_counts.read_rows(page)], [item["id"] for item in rows])
        with self.assertRaisesRegex(SystemExit, "Read 4 records of 6"):
            snapshot_counts.read_rows(lambda offset: dict(page(0), next_offset=None))

    def test_invalid_review_counts_and_undiscovered_tools_fail_the_build(self):
        metadata = json.loads((ROOT / "integrations/openai/product-review.json").read_text())["products"]
        inventory = {row["id"]: row for row in json.loads(
            (ROOT / "docs/plugins/review-tool-inventory-20261028.json").read_text()
        )["products"]}
        invalid = copy.deepcopy(metadata)
        invalid["seiche"]["positive"][0]["tools_triggered"] = "place_private_order"
        with self.assertRaisesRegex(ValueError, "Undiscovered review tool"):
            builder.review_metadata("seiche", invalid, inventory)
        invalid = copy.deepcopy(metadata)
        invalid["seiche"]["negative"].pop()
        with self.assertRaisesRegex(ValueError, "five positive and three negative"):
            builder.review_metadata("seiche", invalid, inventory)
        invalid = copy.deepcopy(metadata)
        invalid["seiche"]["positive"][0]["expected_behavior"] = ""
        with self.assertRaisesRegex(ValueError, "Empty positive review field"):
            builder.review_metadata("seiche", invalid, inventory)

    def test_metadata_only_review_does_not_invent_app_access_or_assessment_inputs(self):
        metadata = json.loads((ROOT / "integrations/openai/product-review.json").read_text())["products"]
        app_tools = {case["tools_triggered"] for case in metadata["myquant-app"]["positive"]}
        self.assertLessEqual(app_tools, {"list_capabilities", "get_health"})
        sandbox_tools = {case["tools_triggered"] for case in metadata["trade-safety"]["positive"]}
        self.assertEqual(sandbox_tools, {"trade_safety_capabilities"})

    def test_every_generated_manifest_meets_public_submission_limits(self):
        generated = builder.build()
        for path, body in generated.items():
            if path.endswith("/.codex-plugin/plugin.json"):
                manifest = json.loads(body)
                builder.validate_submission_metadata(manifest)
                self.assertLessEqual(len(manifest["interface"]["shortDescription"]), 30)

    def test_public_listing_text_boundaries_are_enforced(self):
        manifest = json.loads((ROOT / "plugins/liquilens/.codex-plugin/plugin.json").read_text())
        for field, maximum in (("displayName", 30), ("shortDescription", 30),
                               ("longDescription", 4000), ("developerName", 80)):
            with self.subTest(field=field):
                candidate = copy.deepcopy(manifest)
                candidate["interface"][field] = "x" * maximum
                builder.validate_submission_metadata(candidate)
                candidate["interface"][field] += "x"
                with self.assertRaisesRegex(ValueError, field):
                    builder.validate_submission_metadata(candidate)
        candidate = copy.deepcopy(manifest)
        candidate["interface"]["defaultPrompt"] = ["x" * 128]
        builder.validate_submission_metadata(candidate)
        candidate["interface"]["defaultPrompt"] = ["x" * 129]
        with self.assertRaisesRegex(ValueError, "defaultPrompt"):
            builder.validate_submission_metadata(candidate)

    def test_listing_links_and_prompt_rules_fail_before_archive_generation(self):
        manifest = json.loads((ROOT / "plugins/liquilens/.codex-plugin/plugin.json").read_text())
        for field in ("websiteURL", "supportURL", "privacyPolicyURL", "termsOfServiceURL"):
            candidate = copy.deepcopy(manifest)
            candidate["interface"][field] = "https://name:secret@example.com"
            with self.assertRaisesRegex(ValueError, field):
                builder.validate_submission_metadata(candidate)
        for prompts in (["same", "same"], ["one", "two", "three", "four"], ["Ask @example"]):
            candidate = copy.deepcopy(manifest)
            candidate["interface"]["defaultPrompt"] = prompts
            with self.assertRaisesRegex(ValueError, "defaultPrompt"):
                builder.validate_submission_metadata(candidate)


if __name__ == "__main__":
    unittest.main()
