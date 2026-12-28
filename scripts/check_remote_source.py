#!/usr/bin/env python3
"""Is the pinned live Worker the reviewed source? The website's repository is private, so this has two halves.

    python3 scripts/check_remote_source.py --site <checkout of the website> --write
        Runs where the release is signed. The pinned commit must be on the website's main line, and none of the Worker's
        inputs may have changed there since. The result is written, with its time, into ops/release/remote-mcp.json,
        so it becomes part of the signed release commit.
    python3 scripts/check_remote_source.py --record
        Runs in the public release workflow, which cannot read that repository. It accepts only a complete record for
        exactly the pinned commit that is younger than MAX_AGE_HOURS. The live Worker itself is tested right after it
        by verify_remote_mcp.py.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PIN = Path(__file__).resolve().parents[1] / "ops" / "release" / "remote-mcp.json"
MAX_AGE_HOURS = 24
COMMIT = re.compile(r"[0-9a-f]{40}")


def _git(site: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(site), *arguments], capture_output=True, text=True, check=False
    )


def compare(site: Path, pin: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Compare the pinned commit with the website's main line as it stands on GitHub now."""
    worker = pin["worker_source_commit"]
    if not COMMIT.fullmatch(worker):
        raise RuntimeError("the pinned Worker commit is not a full commit id")
    fetched = _git(site, "fetch", "--quiet", "origin", "main")
    if fetched.returncode:
        raise RuntimeError(f"the website's main line could not be read: {fetched.stderr.strip()}")
    main = _git(site, "rev-parse", "FETCH_HEAD").stdout.strip()
    if not COMMIT.fullmatch(main):
        raise RuntimeError("the website's main line has no commit id")
    if _git(site, "merge-base", "--is-ancestor", worker, main).returncode:
        raise RuntimeError("the pinned Worker commit is not on the website's main line")
    changed = _git(site, "diff", "--name-only", worker, main, "--", *pin["source_paths"])
    if changed.returncode:
        raise RuntimeError(f"the Worker's inputs could not be compared: {changed.stderr.strip()}")
    names = changed.stdout.split()
    if names:
        raise RuntimeError(f"{len(names)} Worker inputs changed since the pinned commit, first {names[0]}")
    return {
        "worker_source_commit": worker,
        "site_main_commit": main,
        "source_paths": list(pin["source_paths"]),
        "result": "on_main_and_inputs_unchanged",
        "checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def require_record(pin: dict[str, Any], now: datetime) -> None:
    """Refuse a missing, foreign, future or old record."""
    record = pin.get("source_check")
    if not isinstance(record, dict):
        raise RuntimeError("the pin holds no source check: run this script with --site ... --write before signing")
    if record.get("worker_source_commit") != pin["worker_source_commit"]:
        raise RuntimeError("the source check belongs to another Worker commit")
    if record.get("source_paths") != pin["source_paths"]:
        raise RuntimeError("the source check covered other files")
    if record.get("result") != "on_main_and_inputs_unchanged":
        raise RuntimeError("the source check did not pass")
    if not COMMIT.fullmatch(str(record.get("site_main_commit"))):
        raise RuntimeError("the source check names no commit of the website")
    checked = datetime.strptime(record["checked_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    if checked > now + timedelta(minutes=5):
        raise RuntimeError("the source check is dated in the future")
    if now - checked > timedelta(hours=MAX_AGE_HOURS):
        raise RuntimeError(f"the source check is older than {MAX_AGE_HOURS} hours: run it again and sign again")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    kind = parser.add_mutually_exclusive_group(required=True)
    kind.add_argument("--site", type=Path)
    kind.add_argument("--record", action="store_true")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--pin", type=Path, default=PIN)
    args = parser.parse_args()
    pin = json.loads(args.pin.read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    try:
        if args.record:
            require_record(pin, now)
            print(f"source check of {pin['source_check']['checked_at']} accepted for {pin['worker_source_commit']}")
            return 0
        pin["source_check"] = compare(args.site, pin, now)
    except RuntimeError as error:
        print(f"REFUSED: {error}", file=sys.stderr)
        return 1
    if args.write:
        args.pin.write_text(json.dumps(pin, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(pin["source_check"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
