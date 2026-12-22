"""Offline tests for the clean-install checks. No E2B key or network needed."""

import contextlib
import io
import json
import pathlib
import re
import sys
import tempfile
import unittest
import unittest.mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from financial_evidence import e2b  # noqa: E402
from financial_evidence.e2b import clean_install  # noqa: E402


def answer(ok=True, **extra):
    def runner(job):
        steps = [{"command": " ".join(command), "ok": ok} for command, _ in job.params["steps"]]
        return {"result": {"target": job.params["target"], "ok": ok, "install": {"ok": True, "error": None},
                           "steps": steps, **extra},
                "executed_in": "e2b-sandbox", "usage": {"estimated_usd": 0.001}}
    return runner


class CleanInstallTests(unittest.TestCase):
    def test_every_target_builds_a_job_with_only_its_own_hosts(self):
        self.assertIn("clean_install", [item["name"] for item in e2b.list_jobs()])
        for name, target in clean_install.TARGETS.items():
            built = e2b.build("clean_install", target=name)
            compile(built.code, name, "exec")
            index = ("registry.npmjs.org",) if target["index"] == "npm" else ("pypi.org", "files.pythonhosted.org")
            self.assertEqual(built.hosts, index + tuple(target["hosts"]))
            self.assertEqual(built.packages, ())

    def test_only_listed_packages_can_be_installed(self):
        with self.assertRaises(ValueError):
            e2b.build("clean_install", target="left-pad; rm -rf /")

    def test_a_set_that_could_pass_the_limit_does_not_start(self):
        started = []
        with self.assertRaises(e2b.SandboxError):
            clean_install.check(["noisefloor", "seiche"], runner=started.append, max_usd=0.01)
        self.assertEqual(started, [])

    def test_the_default_limit_covers_every_target(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(clean_install.main([], runner=answer()), 0)

    def test_one_broken_sandbox_does_not_hide_the_others(self):
        def runner(job):
            if job.params["target"] == "seiche":
                raise RuntimeError("gone | away")
            return answer()(job)

        report = clean_install.check(["noisefloor", "seiche"], runner=runner, max_usd=1)
        self.assertEqual([(r["target"], r["ok"]) for r in report["results"]], [("noisefloor", True), ("seiche", False)])
        self.assertFalse(report["ok"])
        self.assertIn("| seiche | broken | RuntimeError: gone / away |", clean_install.summary(report))

    def test_a_broken_package_fails_the_command_and_is_written_down(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            out, table = pathlib.Path(folder, "r.json"), pathlib.Path(folder, "s.md")
            code = clean_install.main(["--targets", "noisefloor", "--out", str(out), "--summary", str(table)],
                                      runner=answer(ok=False))
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out.read_text())["ok"])
            self.assertIn("noisefloor capabilities", table.read_text())

    def test_no_key_is_a_failure_not_a_pass(self):
        with contextlib.redirect_stdout(io.StringIO()), unittest.mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(clean_install.main(["--targets", "noisefloor"]), 1)

    def test_an_install_that_fails_is_reported_by_the_program_itself(self):
        job = clean_install.clean_install("noisefloor")
        broken = e2b.SandboxJob(name=job.name, body=job.body, hosts=job.hosts, timeout=120,
                                params=dict(job.params, package="./no-such-package"))
        result = e2b.run_local(broken)["result"]
        self.assertFalse(result["ok"])
        self.assertFalse(result["install"]["ok"])
        self.assertEqual(result["steps"], [])


class WorkflowTests(unittest.TestCase):
    TEXT = (ROOT / ".github/workflows/e2b-clean-installs.yml").read_text(encoding="utf-8")

    def test_the_key_is_used_only_on_main_and_never_for_a_pull_request(self):
        self.assertEqual(self.TEXT.count("secrets.E2B_API_KEY"), 1)
        sandbox = self.TEXT.split("  sandbox:")[1]
        self.assertIn("secrets.E2B_API_KEY", sandbox)
        self.assertIn("github.event_name != 'pull_request' && github.ref == 'refs/heads/main'", sandbox)
        self.assertNotIn("pull_request_target", self.TEXT)

    def test_actions_are_pinned_and_permissions_are_read_only(self):
        self.assertTrue(all(re.search(r"@[0-9a-f]{40}", line) for line in self.TEXT.splitlines() if "uses:" in line))
        self.assertNotIn("write", self.TEXT)


if __name__ == "__main__":
    unittest.main()
