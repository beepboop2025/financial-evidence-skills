import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import liquilens_e2b as e2b  # noqa: E402


class FakeLogs:
    def __init__(self, stdout):
        self.stdout = stdout


class FakeExecution:
    def __init__(self, stdout, error=None):
        self.logs = FakeLogs(stdout)
        self.error = error


class FakeSandbox:
    def __init__(self, execution):
        self.execution = execution
        self.code = None
        self.killed = False

    def run_code(self, code):
        self.code = code
        return self.execution

    def kill(self):
        self.killed = True


def factory_for(sandbox):
    return lambda timeout: sandbox


class ReviewTests(unittest.TestCase):
    def test_runs_in_sandbox_and_keeps_receipts(self):
        payload = {"rows": [{"slug": "cosmos-ucb", "status": "ok", "sha256": "ab" * 32}]}
        box = FakeSandbox(FakeExecution(["noise\n", e2b.RESULT_MARKER + json.dumps(payload) + "\n"]))
        result = e2b.run_bank_review(["Cosmos-UCB"], sandbox_factory=factory_for(box))
        self.assertTrue(box.killed)
        self.assertIn("'cosmos-ucb'", box.code)
        self.assertEqual(result["rows"][0]["sha256"], "ab" * 32)
        self.assertEqual(result["executed_in"], "e2b-sandbox")

    def test_sandbox_is_killed_when_run_fails(self):
        box = FakeSandbox(FakeExecution([], error="NameError"))
        with self.assertRaises(RuntimeError):
            e2b.run_bank_review(["au-sfb"], sandbox_factory=factory_for(box))
        self.assertTrue(box.killed)

    def test_missing_result_is_an_error_not_an_empty_table(self):
        box = FakeSandbox(FakeExecution(["hello\n"]))
        with self.assertRaises(RuntimeError):
            e2b.run_bank_review(["au-sfb"], sandbox_factory=factory_for(box))

    def test_rejects_unsafe_or_empty_slugs(self):
        for bad in ([], ["../etc"], ["a b"], ["x" * 70], ["ok-slug"] * 26):
            with self.assertRaises(ValueError):
                e2b.build_review_code(bad)

    def test_generated_code_compiles(self):
        compile(e2b.build_review_code(["au-sfb", "federal-bank"]), "<sandbox>", "exec")

    def test_tool_spec_matches_limits(self):
        props = e2b.TOOL_SPEC["input_schema"]["properties"]["slugs"]
        self.assertEqual(props["maxItems"], e2b.MAX_SLUGS)


if __name__ == "__main__":
    unittest.main()
