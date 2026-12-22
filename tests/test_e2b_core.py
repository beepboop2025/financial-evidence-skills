"""Offline tests for the E2B sandbox core. No E2B key or network needed."""

import io
import json
import os
import pathlib
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from financial_evidence import e2b  # noqa: E402
from financial_evidence.e2b import __main__ as cli  # noqa: E402
from financial_evidence.e2b import jobs, runner  # noqa: E402


class FakeLogs:
    def __init__(self, stdout):
        self.stdout = stdout


class FakeExecution:
    def __init__(self, stdout, error=None):
        self.logs = FakeLogs(stdout)
        self.error = error


class FakeCommands:
    def __init__(self, exit_code=0, raises=False):
        self.exit_code = exit_code
        self.raises = raises
        self.ran = []

    def run(self, command, timeout=None):
        self.ran.append(command)
        if self.raises:  # what the real client does on a non-zero exit
            error = RuntimeError("Command exited")
            error.exit_code = self.exit_code
            raise error
        return type("Outcome", (), {"exit_code": self.exit_code})()


class FakeSandbox:
    sandbox_id = "sbx-test"

    def __init__(self, execution, commands=None):
        self.execution = execution
        self.commands = commands
        self.code = None
        self.timeout = None
        self.killed = False

    def run_code(self, code, timeout=None):
        self.code, self.timeout = code, timeout
        return self.execution

    def kill(self):
        self.killed = True


def job(**overrides):
    values = dict(name="unit_job", body="emit({'ok': PARAMS['n']})", params={"n": 1}, hosts=("api.liquilens.in",))
    values.update(overrides)
    return e2b.SandboxJob(**values)


class RunnerTests(unittest.TestCase):
    def test_runs_in_sandbox_and_returns_an_envelope(self):
        box = FakeSandbox(FakeExecution(["noise\n", e2b.RESULT_MARKER + json.dumps({"ok": 1}) + "\n"]))
        envelope = e2b.run_job(job(), sandbox_factory=lambda j: box)
        self.assertTrue(box.killed)
        self.assertEqual(envelope["result"], {"ok": 1})
        self.assertEqual(envelope["executed_in"], "e2b-sandbox")
        self.assertEqual(envelope["sandbox_id"], "sbx-test")
        self.assertEqual(envelope["code_sha256"], job().code_sha256)
        self.assertEqual(box.code, job().code)
        self.assertEqual(envelope["schema"], runner.SCHEMA)

    def test_sandbox_is_killed_when_the_code_fails(self):
        box = FakeSandbox(FakeExecution([], error="NameError"))
        with self.assertRaises(e2b.SandboxError):
            e2b.run_job(job(), sandbox_factory=lambda j: box)
        self.assertTrue(box.killed)

    def test_missing_result_is_an_error_not_an_empty_answer(self):
        box = FakeSandbox(FakeExecution(["hello\n"]))
        with self.assertRaises(e2b.SandboxError):
            e2b.run_job(job(), sandbox_factory=lambda j: box)
        self.assertTrue(box.killed)

    def test_failed_package_install_stops_the_run(self):
        commands = FakeCommands(exit_code=1)
        box = FakeSandbox(FakeExecution([]), commands)
        with self.assertRaises(e2b.SandboxError):
            e2b.run_job(job(packages=("pdfplumber==0.11.4",)), sandbox_factory=lambda j: box)
        self.assertTrue(box.killed)
        self.assertIn("pdfplumber==0.11.4", commands.ran[0])
        self.assertIsNone(box.code)

    def test_a_raised_install_failure_is_the_same_error(self):
        box = FakeSandbox(FakeExecution([]), FakeCommands(exit_code=1, raises=True))
        with self.assertRaises(e2b.SandboxError):
            e2b.run_job(job(packages=("pdfplumber==0.11.4",)), sandbox_factory=lambda j: box)
        self.assertTrue(box.killed)

    def test_the_jobs_time_limit_reaches_the_execution(self):
        box = FakeSandbox(FakeExecution([e2b.RESULT_MARKER + "{}"]))
        envelope = e2b.run_job(job(timeout=1800), sandbox_factory=lambda j: box)
        self.assertEqual(box.timeout, 1800)
        self.assertGreaterEqual(envelope["usage"]["estimated_usd"], 0)

    def test_the_listed_rate(self):
        self.assertAlmostEqual(e2b.estimate_usd(3600), 0.1332)
        self.assertAlmostEqual(job(timeout=300).worst_case_usd, e2b.estimate_usd(360))

    def test_sandbox_run_needs_a_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(e2b.SandboxError) as caught:
                e2b.run_job(job())
        self.assertIn("E2B_API_KEY", str(caught.exception))

    def test_egress_adds_package_index_only_when_installing(self):
        self.assertEqual(job().egress, ["api.liquilens.in"])
        self.assertIn("pypi.org", job(packages=("pypdf==5.1.0",)).egress)

    def test_job_validation(self):
        for bad in (dict(name="Bad-Name"), dict(packages=("pypdf",)), dict(packages=("pypdf>=5",)),
                    dict(hosts=("https://x.example",)), dict(timeout=5), dict(params={"_hosts": []})):
            with self.assertRaises(ValueError):
                job(**bad)

    def test_parameters_are_bound_as_json_not_formatted(self):
        tricky = job(params={"n": "'); import os; ('"}, body="emit({'n': PARAMS['n']})")
        compile(tricky.code, "<job>", "exec")
        self.assertEqual(e2b.run_local(tricky)["result"], {"n": "'); import os; ('"})


class LocalRunTests(unittest.TestCase):
    def test_local_run_executes_the_same_code(self):
        envelope = e2b.run_local(job())
        self.assertEqual(envelope["result"], {"ok": 1})
        self.assertEqual(envelope["executed_in"], "local-subprocess")

    def test_local_run_refuses_undeclared_hosts(self):
        bad = job(body="fetch('https://example.org/x')\nemit({})")
        with self.assertRaises(e2b.SandboxError) as caught:
            e2b.run_local(bad)
        self.assertIn("PermissionError", str(caught.exception))

    def test_a_redirect_must_stay_on_declared_hosts(self):
        probe = job(body="""
handler = _DeclaredRedirects()
request = _Request("https://api.liquilens.in/a")
refused = []
for target in ("https://example.org/x", "http://api.liquilens.in/x"):
    try:
        handler.redirect_request(request, None, 302, "", {}, target)
    except PermissionError:
        refused.append(target)
kept = handler.redirect_request(request, None, 302, "", {}, "https://api.liquilens.in/b").full_url
emit({"refused": len(refused), "kept": kept})""")
        self.assertEqual(e2b.run_local(probe)["result"], {"refused": 2, "kept": "https://api.liquilens.in/b"})

    def test_local_run_never_passes_the_key(self):
        probe = job(body="import os\nemit({'key': os.environ.get('E2B_API_KEY')})")
        with mock.patch.dict(os.environ, {"E2B_API_KEY": "secret-value"}):
            self.assertIsNone(e2b.run_local(probe)["result"]["key"])


class JobRegistryTests(unittest.TestCase):
    def test_bank_review_is_registered_and_compiles(self):
        names = [item["name"] for item in e2b.list_jobs()]
        self.assertIn("bank_review", names)
        built = e2b.build("bank_review", slugs=["Cosmos-UCB", "cosmos-ucb", "au-sfb"])
        self.assertEqual(built.params["slugs"], ["cosmos-ucb", "au-sfb"])
        self.assertEqual(built.hosts, ("api.liquilens.in",))
        compile(built.code, "<bank_review>", "exec")

    def test_bad_slugs_never_become_code(self):
        for bad in ([], ["../etc"], ["a b"], ["ok-slug-%d" % i for i in range(26)]):
            with self.assertRaises(ValueError):
                e2b.build("bank_review", slugs=bad)

    def test_unknown_job_and_parameter(self):
        with self.assertRaises(KeyError):
            e2b.build("no_such_job")
        with self.assertRaises(ValueError):
            e2b.build("bank_review", slugs=["au-sfb"], extra=1)

    def test_cli_show_prints_the_code_and_its_hash(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["show", "bank_review", "--param", "slugs=au-sfb"]), 0)
        built = e2b.build("bank_review", slugs=["au-sfb"])
        self.assertIn(built.code_sha256, out.getvalue())

    def test_cli_run_without_key_fails_cleanly(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(cli.main(["run", "bank_review", "--param", "slugs=au-sfb"]), 2)

    def test_installed_packages_add_jobs_through_the_entry_point_group(self):
        loaded = []

        class FakeEntry:
            def load(self):
                loaded.append(True)

        def fake_entry_points(group):
            self.assertEqual(group, jobs.JOB_ENTRY_POINT_GROUP)
            return [FakeEntry()]

        with mock.patch.object(jobs, "_EXTENSIONS_LOADED", False), \
                mock.patch("importlib.metadata.entry_points", fake_entry_points):
            names = [item["name"] for item in jobs.list_jobs()]
            jobs.list_jobs()  # a second read does not import the modules again
        self.assertEqual(loaded, [True])
        self.assertIn("bank_review", names)


if __name__ == "__main__":
    unittest.main()
