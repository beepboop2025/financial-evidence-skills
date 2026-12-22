"""Does the published package still install and start for someone who has never seen it?

Each package gets a fresh sandbox. The job installs the newest published
version the way the documentation says, runs its first commands and checks what
they print. It is unpinned on purpose, because that is what a new user gets;
the result lists every version that was installed.

Only packages this project publishes are listed.
``scripts/check_clean_installs.py`` checks them all under one spending limit.
"""

from __future__ import annotations

import argparse
import json
import sys

from . import jobs
from .runner import SandboxError, SandboxJob, run_job, run_local

PYPI = ("pypi.org", "files.pythonhosted.org")
NPM = ("registry.npmjs.org",)
API = "api.liquilens.in"
AGENTS = "agents.seiche.info"

# name -> index, package, hosts its commands read, and [command, text the output must contain]
TARGETS: dict[str, dict] = {
    "financial-evidence": {"index": "pypi", "package": "financial-evidence", "hosts": (AGENTS,), "steps": [
        [["financial-evidence", "--version"], "financial-evidence"],
        [["financial-evidence", "start"], "Choose one research task"],
        [["financial-evidence", "route", "--topic", "money-market", "--format", "json"], "financial-evidence-routes"],
    ]},
    "noisefloor": {"index": "pypi", "package": "noisefloor", "hosts": (), "steps": [
        [["noisefloor", "capabilities"], "noisefloor.capabilities"],
    ]},
    "seiche": {"index": "pypi", "package": "seiche", "hosts": (), "steps": [
        [["seiche", "--help"], "operator CLI"],
        [["seiche", "research", "--help"], "--topic"],
    ]},
    "liquilens-python": {"index": "pypi", "package": "liquilens", "hosts": (API,), "steps": [
        [["liquilens", "--version"], "liquilens"],
        [["liquilens", "resolve", "AU Small Finance Bank"], "inst:in/"],
    ]},
    "liquilens-npm": {"index": "npm", "package": "liquilens", "hosts": (API,), "steps": [
        [["liquilens", "--version"], "."],
        [["liquilens", "lens", "au-sfb", "--json"], "inst:in/"],
    ]},
}

BODY = r'''
import os
import shutil
import subprocess
import sys
import tempfile

_home = tempfile.mkdtemp(prefix="clean-install-")
_env = {"PATH": os.environ.get("PATH", ""), "HOME": _home, "LANG": "C.UTF-8", "NO_COLOR": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1", "NO_UPDATE_NOTIFIER": "1"}
# A proxy or a private certificate store belongs to the machine, not to the package under test.
_env.update({key: value for key, value in os.environ.items()
             if key.lower() in ("https_proxy", "http_proxy", "no_proxy") or key in
             ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "PIP_CERT", "NODE_EXTRA_CA_CERTS", "NODE_USE_ENV_PROXY")})


def _run(command, seconds):
    try:
        done = subprocess.run(command, cwd=_home, env=_env, capture_output=True, text=True, timeout=seconds,
                              stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired:
        return None, "", "timed out"
    except OSError as exc:
        return None, "", type(exc).__name__


def _tail(text):
    return "\n".join(text.strip().splitlines()[-6:])[-600:]


_index, _package = PARAMS["index"], PARAMS["package"]
_result = {"target": PARAMS["target"], "index": _index, "package": _package, "steps": []}
if _index == "npm":
    _bin = os.path.join(_home, "node_modules", ".bin")
    _tools = shutil.which("npm")
    _code, _out, _err = _run(["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund", _package], 300) \
        if _tools else (None, "", "npm is not in this sandbox")
    _list = ["npm", "ls", "--all", "--parseable", "--long"]
else:
    _bin = os.path.join(_home, "venv", "bin")
    _code, _out, _err = _run([sys.executable, "-m", "venv", os.path.join(_home, "venv")], 120)
    if _code == 0:
        _code, _out, _err = _run([os.path.join(_bin, "python"), "-m", "pip", "install", "--quiet", _package], 300)
    _list = [os.path.join(_bin, "python"), "-m", "pip", "freeze"]
_result["install"] = {"ok": _code == 0, "exit_code": _code, "error": None if _code == 0 else _tail(_err or _out)}
if _code == 0:
    _names = _run(_list, 60)[1].splitlines()
    _result["installed"] = sorted(line.split(":")[1] if _index == "npm" and line.count(":") else line for line in _names)
    for _command, _expected in PARAMS["steps"]:
        _code, _out, _err = _run([os.path.join(_bin, _command[0]), *_command[1:]], 90)
        _ok = _code == 0 and _expected in _out + _err
        _result["steps"].append({"command": " ".join(_command), "ok": _ok, "exit_code": _code,
                                 "expected": _expected, "output": None if _ok else _tail(_err or _out)})
_result["ok"] = _result["install"]["ok"] and all(step["ok"] for step in _result["steps"])
shutil.rmtree(_home, ignore_errors=True)
emit(_result)
'''


@jobs.register("clean_install", "Install one of this project's published packages from scratch and run its first commands.",
               {"target": "str"})
def clean_install(target: str) -> SandboxJob:
    try:
        spec = TARGETS[target]
    except KeyError:
        raise ValueError(f"unknown target {target!r}; known targets: {', '.join(TARGETS)}") from None
    return SandboxJob(
        name="clean_install",
        body=BODY,
        params={"target": target, "index": spec["index"], "package": spec["package"], "steps": spec["steps"]},
        hosts=(NPM if spec["index"] == "npm" else PYPI) + tuple(spec["hosts"]),
        timeout=900,
        description="Install one published package from scratch and run its first commands.",
    )


def check(targets, *, runner, max_usd: float) -> dict:
    """Every target, or none: a set that could pass the limit does not start."""
    planned = [(name, clean_install(name)) for name in targets]
    worst = sum(job.worst_case_usd for _, job in planned)
    if worst > max_usd:
        raise SandboxError(f"these checks could cost ${worst:.2f}, over the ${max_usd:.2f} limit")
    results = []
    for name, job in planned:
        try:
            envelope = runner(job)
            results.append(dict(envelope["result"], executed_in=envelope["executed_in"], usage=envelope.get("usage")))
        except Exception as exc:  # one broken sandbox must not hide the other results
            results.append({"target": name, "ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
    return {"schema": "financial-evidence.clean-installs.v1", "ok": all(item["ok"] for item in results),
            "worst_case_usd": round(worst, 4), "max_usd": max_usd,
            "estimated_usd": round(sum((item.get("usage") or {}).get("estimated_usd", 0) for item in results), 6),
            "results": results}


def summary(report: dict) -> str:
    lines = ["| Package | Result | What failed |", "|---|---|---|"]
    for item in report["results"]:
        failed = item.get("error") or (item.get("install") or {}).get("error") or \
            "; ".join(step["command"] for step in item.get("steps", []) if not step["ok"])
        cell = " ".join(str(failed or "").split()).replace("|", "/")[:200]
        lines.append(f"| {item['target']} | {'works' if item['ok'] else 'broken'} | {cell} |")
    return "\n".join(lines) + f"\n\nEstimated E2B credit used: ${report['estimated_usd']:.4f}\n"


def main(argv=None, *, runner=None) -> int:
    parser = argparse.ArgumentParser(prog="check_clean_installs.py", description="Check that every published package still installs and starts.")
    parser.add_argument("--targets", nargs="*", choices=sorted(TARGETS), help="default: all of them")
    parser.add_argument("--max-usd", type=float, default=0.25)
    parser.add_argument("--local", action="store_true", help="run on this machine, with no isolation and no E2B key")
    parser.add_argument("--out", help="write the full report to this file")
    parser.add_argument("--summary", help="append a table to this file")
    args = parser.parse_args(argv)
    try:
        report = check(args.targets or list(TARGETS), runner=runner or (run_local if args.local else run_job),
                       max_usd=args.max_usd)
    except SandboxError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(report, indent=2, sort_keys=True)
    for path, body, mode in ((args.out, text + "\n", "w"), (args.summary, summary(report), "a")):
        if path:
            with open(path, mode, encoding="utf-8") as handle:
                handle.write(body)
    print(text)
    return 0 if report["ok"] else 1
