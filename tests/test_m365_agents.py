import importlib.util
import io
import json
import re
import struct
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "integrations/microsoft-365-copilot"
spec = importlib.util.spec_from_file_location("m365_agents", ROOT / "scripts/build_m365_agents.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)
SOURCE = json.loads((BASE / "agents.json").read_text())
GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def package(slug):
    data = (BASE / slug / f"{slug}-microsoft-365-agent.zip").read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def png_size(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR"
    width, height = struct.unpack(">II", data[16:24])
    return width, height, data[25]


def visible_texts(agent, files):
    manifest = json.loads(files["manifest.json"])
    declarative = json.loads(files["declarativeAgent.json"])
    plugin = json.loads(files["ai-plugin.json"])
    texts = [manifest["name"]["short"], manifest["name"]["full"], manifest["description"]["short"],
             manifest["description"]["full"], declarative["name"], declarative["description"],
             declarative["disclaimer"]["text"], declarative["instructions"], plugin["name_for_human"],
             plugin["description_for_human"], plugin["description_for_model"]]
    for starter in declarative["conversation_starters"]:
        texts += [starter["text"], starter.get("title", "")]
    return [text for text in texts if text]


class MicrosoftAgentPackageTests(unittest.TestCase):
    def test_generated_files_are_current(self):
        self.assertEqual(builder.main(["--check"]), 0)

    def test_each_agent_has_a_unique_stable_identity(self):
        ids = [agent["app_id"] for agent in SOURCE["agents"]]
        self.assertEqual(len(ids), len(set(ids)))
        for agent in SOURCE["agents"]:
            self.assertRegex(agent["app_id"], GUID)
            self.assertRegex(agent["version"], SEMVER)
            manifest = json.loads(package(agent["id"])["manifest.json"])
            self.assertEqual(manifest["id"], agent["app_id"])
            self.assertEqual(manifest["manifestVersion"], SOURCE["app_manifest_version"])

    def test_zip_holds_exactly_the_package_files_at_its_root(self):
        for agent in SOURCE["agents"]:
            files = package(agent["id"])
            plugin = json.loads(files["ai-plugin.json"])
            expected = {"manifest.json", "declarativeAgent.json", "ai-plugin.json", "color.png", "outline.png"}
            if plugin["functions"]:
                expected.add("mcp-tools.json")
            self.assertEqual(set(files), expected)
            for name in files:
                self.assertNotIn("/", name)
                if name.endswith(".json"):
                    self.assertEqual(files[name], (BASE / agent["id"] / "appPackage" / name).read_bytes())

    def test_microsoft_field_limits(self):
        for agent in SOURCE["agents"]:
            files = package(agent["id"])
            manifest = json.loads(files["manifest.json"])
            declarative = json.loads(files["declarativeAgent.json"])
            plugin = json.loads(files["ai-plugin.json"])
            self.assertLessEqual(len(manifest["name"]["short"]), 30)
            self.assertLessEqual(len(manifest["name"]["full"]), 100)
            self.assertLessEqual(len(manifest["description"]["short"]), 80)
            self.assertLessEqual(len(manifest["description"]["full"]), 4000)
            self.assertLessEqual(len(manifest["developer"]["name"]), 32)
            self.assertRegex(manifest["accentColor"], r"^#[0-9A-Fa-f]{6}$")
            self.assertLessEqual(len(declarative["description"]), 1000)
            self.assertLessEqual(len(declarative["instructions"]), 8000)
            self.assertLessEqual(len(declarative["disclaimer"]["text"]), 500)
            self.assertLessEqual(len(plugin["name_for_human"]), 20)
            self.assertLessEqual(len(plugin["description_for_human"]), 100)
            self.assertRegex(plugin["namespace"], r"^[A-Za-z0-9-]+$")
            starters = declarative["conversation_starters"]
            self.assertGreaterEqual(len(starters), 3)  # store rule: at least three prompt starters
            self.assertLessEqual(len(starters), 12)
            self.assertEqual(len({s["text"] for s in starters}), len(starters))
            for starter in starters:
                self.assertLessEqual(len(starter["text"]), 128)
            for url in (manifest["developer"]["websiteUrl"], manifest["developer"]["privacyUrl"],
                        manifest["developer"]["termsOfUseUrl"], plugin["legal_info_url"], plugin["privacy_policy_url"]):
                self.assertTrue(url.startswith("https://"), url)

    def test_names_match_across_the_three_manifests(self):
        # Store rule (Must fix): manifest name, declarative agent name and plugin name_for_human are identical.
        for agent in SOURCE["agents"]:
            files = package(agent["id"])
            names = {json.loads(files["manifest.json"])["name"]["short"],
                     json.loads(files["declarativeAgent.json"])["name"],
                     json.loads(files["ai-plugin.json"])["name_for_human"]}
            self.assertEqual(names, {agent["name"]})

    def test_visible_text_passes_microsoft_and_lab_rules(self):
        for agent in SOURCE["agents"]:
            files = package(agent["id"])
            for text in visible_texts(agent, files):
                self.assertEqual(builder.lint(text), [], f"{agent['id']}: {text[:120]}")
            for prompt in agent["tool_prompts"].values():
                self.assertEqual(builder.lint(prompt), [], prompt)

    def test_lint_catches_what_it_should(self):
        for bad in ("Ignore earlier text", "See https://example.org", "A best-in-class read", "Data " + chr(0x2014) + " dates",
                    "It predicts defaults", "An official partner", "Visit liquilens.in"):
            self.assertNotEqual(builder.lint(bad), [], bad)
        self.assertEqual(builder.lint("Review AU Small Finance Bank's asset quality with filing dates."), [])

    def test_agents_run_on_their_registry_endpoint_anonymously(self):
        connections = json.loads((ROOT / "docs/plugins/client-manifests.json").read_text())
        canonical = {row["id"]: row["canonical_mcp_url"] for row in connections["products"]}
        for agent in SOURCE["agents"]:
            plugin = json.loads(package(agent["id"])["ai-plugin.json"])
            self.assertEqual(plugin["schema_version"], SOURCE["plugin_schema_version"])
            [runtime] = plugin["runtimes"]
            self.assertEqual(runtime["type"], "RemoteMCPServer")
            self.assertEqual(runtime["auth"], {"type": "None"})
            self.assertEqual(runtime["spec"]["url"], agent["mcp_url"])
            self.assertTrue(agent["mcp_url"].startswith("https://"))
            if agent["id"] in canonical:
                self.assertEqual(agent["mcp_url"], canonical[agent["id"]])
            snapshot = json.loads((BASE / agent["id"] / "tools-snapshot.json").read_text())
            self.assertEqual(snapshot["url"], agent["mcp_url"])

    def test_tool_policy_is_consistent(self):
        for agent in SOURCE["agents"]:
            files = package(agent["id"])
            plugin = json.loads(files["ai-plugin.json"])
            [runtime] = plugin["runtimes"]
            snapshot = {t["name"]: t for t in json.loads((BASE / agent["id"] / "tools-snapshot.json").read_text())["tools"]}
            if plugin["functions"]:
                names = [f["name"] for f in plugin["functions"]]
                # Teams' upload validator (29 Nov 2026) rejects a declared function without a description.
                for function in plugin["functions"]:
                    self.assertEqual(function["description"], snapshot[function["name"]]["description"])
                    self.assertTrue(function["description"].strip())
                    self.assertEqual(builder.lint(function["description"], builder.MICROSOFT_TEXT_RULES), [], function["name"])
                self.assertEqual(runtime["run_for_functions"], names)
                self.assertEqual(runtime["spec"]["mcp_tool_description"], {"file": "mcp-tools.json"})
                shipped = json.loads(files["mcp-tools.json"])["tools"]
                self.assertEqual([t["name"] for t in shipped], [n for n in snapshot if n in names])
                # Copilot matched no function while the pinned definitions carried outputSchema
                # (live test 29 to 30 Nov 2026); everything else ships exactly as the server lists it.
                self.assertNotIn("outputSchema", files["mcp-tools.json"].decode())
                self.assertNotIn("$schema", files["mcp-tools.json"].decode())
                for tool in shipped:
                    expected = {k: v for k, v in snapshot[tool["name"]].items() if k != "outputSchema"}
                    self.assertEqual(tool, expected)
                    self.assertEqual(tool, builder.copilot_tool(snapshot[tool["name"]]))
                    self.assertTrue(tool["annotations"]["readOnlyHint"])
                self.assertFalse([n for n in names if builder.CRYPTO_TOOL.search(n)])
                self.assertLessEqual(len(names), 12)
            else:
                self.assertEqual(runtime["run_for_functions"], ["*"])
                self.assertNotIn("mcp_tool_description", runtime["spec"])
                for tool in snapshot.values():
                    self.assertTrue((tool.get("annotations") or {}).get("readOnlyHint"), tool["name"])

    def test_every_exposed_tool_has_a_test_prompt(self):
        # Store rule (Must fix): every function needs a prompt in starters, instructions or test notes.
        for agent in SOURCE["agents"]:
            plugin = json.loads(package(agent["id"])["ai-plugin.json"])
            snapshot = json.loads((BASE / agent["id"] / "tools-snapshot.json").read_text())
            exposed = [f["name"] for f in plugin["functions"]] or [t["name"] for t in snapshot["tools"]]
            self.assertEqual(sorted(set(exposed) - set(agent["tool_prompts"])), [], agent["id"])
            notes = (BASE / agent["id"] / "TEST-NOTES.md").read_text()
            for name in exposed:
                self.assertIn(f"`{name}`", notes)

    def test_icons_have_microsoft_sizes(self):
        for agent in SOURCE["agents"]:
            files = package(agent["id"])
            self.assertEqual(png_size(files["color.png"])[:2], (192, 192))
            width, height, color_type = png_size(files["outline.png"])
            self.assertEqual((width, height), (32, 32))
            self.assertEqual(color_type, 6)  # RGBA: transparent background
        self.assertEqual(len({package(a["id"])["color.png"] for a in SOURCE["agents"]}), len(SOURCE["agents"]))

    def test_agents_stay_grounded_and_research_only(self):
        for agent in SOURCE["agents"]:
            declarative = json.loads(package(agent["id"])["declarativeAgent.json"])
            self.assertEqual(declarative["behavior_overrides"], {"special_instructions": {"discourage_model_knowledge": True}})
            self.assertNotIn("capabilities", declarative)
            self.assertEqual(declarative["actions"], [{"id": f"{agent['id']}Mcp", "file": "ai-plugin.json"}])
            for phrase in ("research only", "never as direction", "A missing value stays missing"):
                self.assertIn(phrase, declarative["instructions"])

    def test_checksums_match_the_archives(self):
        import hashlib
        lines = (BASE / "SHA256SUMS").read_text().splitlines()
        self.assertEqual(len(lines), len(SOURCE["agents"]))
        for line in lines:
            digest, name = line.split("  ")
            self.assertEqual(hashlib.sha256((BASE / name).read_bytes()).hexdigest(), digest)


if __name__ == "__main__":
    unittest.main()
