import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_remote_source as check  # noqa: E402

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)


def git(folder, *arguments):
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", "-C", str(folder), *arguments],
        capture_output=True, text=True, check=True,
    )
    return done.stdout.strip()


class RemoteSourceCheck(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        base = Path(self.folder.name)
        self.site, self.copy = base / "site", base / "copy"
        self.site.mkdir()
        git(self.site, "init", "-q", "-b", "main")
        (self.site / "edge").mkdir()
        (self.site / "edge" / "worker.mjs").write_text("one\n")
        (self.site / "page.html").write_text("one\n")
        self.worker = self.commit("worker")
        git(base, "clone", "-q", str(self.site), str(self.copy))
        self.pin = {"worker_source_commit": self.worker, "source_paths": ["edge"]}

    def commit(self, words):
        git(self.site, "add", ".")
        git(self.site, "commit", "-q", "-m", words)
        return git(self.site, "rev-parse", "HEAD")

    def refused(self, words, call):
        with self.assertRaises(RuntimeError) as caught:
            call()
        self.assertIn(words, str(caught.exception))

    def test_a_page_may_change_but_no_worker_input(self):
        (self.site / "page.html").write_text("two\n")
        main = self.commit("page")
        record = check.compare(self.copy, self.pin, NOW)
        self.assertEqual(record["site_main_commit"], main)
        self.assertEqual(record["checked_at"], "2026-12-28T12:00:00Z")
        check.require_record({**self.pin, "source_check": record}, NOW + timedelta(hours=1))
        (self.site / "edge" / "worker.mjs").write_text("two\n")
        self.commit("worker again")
        self.refused("Worker inputs changed", lambda: check.compare(self.copy, self.pin, NOW))

    def test_a_commit_beside_the_main_line_is_refused(self):
        git(self.site, "checkout", "-q", "-b", "aside")
        (self.site / "edge" / "worker.mjs").write_text("aside\n")
        aside = self.commit("aside")
        git(self.site, "checkout", "-q", "main")
        git(self.copy, "fetch", "-q", "origin", "aside")
        self.refused("not on the website's main line",
                     lambda: check.compare(self.copy, {**self.pin, "worker_source_commit": aside}, NOW))

    def test_only_a_fresh_record_for_this_pin_is_accepted(self):
        record = check.compare(self.copy, self.pin, NOW)
        good = {**self.pin, "source_check": record}
        check.require_record(good, NOW)
        self.refused("holds no source check", lambda: check.require_record(self.pin, NOW))
        self.refused("older than", lambda: check.require_record(good, NOW + timedelta(hours=check.MAX_AGE_HOURS, seconds=1)))
        self.refused("in the future", lambda: check.require_record(good, NOW - timedelta(minutes=6)))
        self.refused("another Worker commit", lambda: check.require_record({**good, "worker_source_commit": "0" * 40}, NOW))
        self.refused("other files", lambda: check.require_record({**good, "source_paths": []}, NOW))
        self.refused("did not pass", lambda: check.require_record({**good, "source_check": {**record, "result": "x"}}, NOW))

    def test_the_command_writes_the_record_and_the_release_run_reads_it(self):
        pin = Path(self.folder.name) / "pin.json"
        pin.write_text(json.dumps(self.pin))
        script = [sys.executable, "-B", str(ROOT / "scripts" / "check_remote_source.py"), "--pin", str(pin)]
        self.assertEqual(subprocess.run([*script, "--record"], capture_output=True).returncode, 1)
        self.assertEqual(subprocess.run([*script, "--site", str(self.copy), "--write"], capture_output=True).returncode, 0)
        self.assertEqual(subprocess.run([*script, "--record"], capture_output=True).returncode, 0)

    def test_the_release_run_never_needs_the_private_repository(self):
        text = (ROOT / ".github" / "workflows" / "release-container.yml").read_text()
        self.assertNotIn("liquilens-site.git", text)
        self.assertLess(text.index("check_remote_source.py --record"), text.index("scripts/verify_remote_mcp.py \\"))
        self.assertLess(text.index("scripts/verify_remote_mcp.py \\"), text.index("\n  python-build:"))


if __name__ == "__main__":
    unittest.main()
