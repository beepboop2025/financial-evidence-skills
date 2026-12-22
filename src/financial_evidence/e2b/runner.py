"""Run LiquiLens research jobs inside E2B sandboxes.

A job is a short Python program plus its parameters. The program runs in a
fresh E2B sandbox, reads only the hosts the job declares, prints one result
line and the sandbox is always shut down afterwards. The caller receives an
envelope with the job name, a SHA-256 of the exact code that ran, the sandbox
id and both clocks, so a reviewer can tie every figure back to one run.

The same program can run locally in an isolated ``python -I`` subprocess for
dry runs and offline tests (``run_local``). That path has no sandbox
isolation and is labelled ``local-subprocess`` in the envelope.

Requires ``pip install "financial-evidence[e2b]"`` and ``E2B_API_KEY`` in the
environment for sandbox runs. The key is read from the environment only; it is
never written to a file, a log line or an envelope.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Mapping

SCHEMA = "financial-evidence.e2b-run.v1"
RESULT_MARKER = "FINEV_E2B_RESULT="
KEY_ENV = "E2B_API_KEY"
DEFAULT_TIMEOUT = 300
MAX_TIMEOUT = 3600
NAME = re.compile(r"^[a-z][a-z0-9_]{1,62}$")
HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
# Only exact pins: a sandbox run must be reproducible from its envelope.
PINNED = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?==[A-Za-z0-9.+!-]+$")
PACKAGE_HOSTS = ("pypi.org", "files.pythonhosted.org")
LIMITATIONS = (
    "Research over public records, not a credit rating, investment advice or an attestation. "
    "Missing evidence stays missing; nothing is filled from memory."
)

# Listed rates and default size, https://docs.e2b.dev/faq/calculate-sandbox-price, read 22 Dec 2026.
VCPU_USD_PER_SECOND = 0.000014
GIB_USD_PER_SECOND = 0.0000045
DEFAULT_CPUS = 2
DEFAULT_MEMORY_MB = 2048
STARTUP_ALLOWANCE = 60  # default_factory gives a sandbox this much longer than its job


def estimate_usd(seconds: float, *, cpus: int = DEFAULT_CPUS, memory_mb: int = DEFAULT_MEMORY_MB) -> float:
    """Sandbox cost at the listed rates. The E2B console has the billed amount."""
    return seconds * (cpus * VCPU_USD_PER_SECOND + memory_mb / 1024 * GIB_USD_PER_SECOND)


# Prepended to every job. Jobs call fetch()/fetch_json() so each read is
# checked against the declared hosts and carries a SHA-256 receipt.
PRELUDE = r'''
import hashlib as _hashlib
import json as _json
from datetime import datetime as _dt, timezone as _tz
from urllib.parse import urlsplit as _urlsplit
from urllib.request import (
    HTTPRedirectHandler as _Redirects, Request as _Request, build_opener as _build_opener,
    install_opener as _install_opener, urlopen as _urlopen,
)

PARAMS = _json.loads(__PARAMS__)
_HOSTS = frozenset(PARAMS.get("_hosts", ()))
_MARKER = __MARKER__


def now_utc():
    return _dt.now(_tz.utc).isoformat()


def _declared(url):
    parts = _urlsplit(url)
    if parts.scheme != "https" or (parts.hostname or "") not in _HOSTS:
        raise PermissionError(f"host not declared by this job: {parts.hostname}")


class _DeclaredRedirects(_Redirects):
    """A redirect is a new read: it must be https and on a declared host too."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _declared(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_install_opener(_build_opener(_DeclaredRedirects))


def fetch(url, accept="*/*", timeout=30, max_bytes=50_000_000):
    """Read one public URL from a declared host. Returns (bytes, receipt)."""
    _declared(url)
    request = _Request(url, headers={"Accept": accept, "User-Agent": "FinancialEvidence-E2B/1.0"})
    with _urlopen(request, timeout=timeout) as response:
        body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ValueError("response larger than the job allows")
    receipt = {"url": url, "sha256": _hashlib.sha256(body).hexdigest(), "bytes": len(body),
               "retrieved_utc": now_utc()}
    return body, receipt


def fetch_json(url, timeout=30):
    body, receipt = fetch(url, accept="application/json", timeout=timeout)
    return _json.loads(body.decode("utf-8")), receipt


def emit(result):
    print(_MARKER + _json.dumps(result, sort_keys=True, default=str), flush=True)
'''


class SandboxError(RuntimeError):
    """The job did not finish with a result. Never read as an empty answer."""


@dataclass(frozen=True)
class SandboxJob:
    """One program, its parameters and the hosts it may read."""

    name: str
    body: str
    params: Mapping[str, Any] = field(default_factory=dict)
    hosts: tuple[str, ...] = ()
    packages: tuple[str, ...] = ()
    timeout: int = DEFAULT_TIMEOUT
    description: str = ""

    def __post_init__(self):
        if not NAME.match(self.name):
            raise ValueError(f"job name must be lower-case letters, digits or _: {self.name!r}")
        if not isinstance(self.timeout, int) or not 10 <= self.timeout <= MAX_TIMEOUT:
            raise ValueError(f"timeout must be 10 to {MAX_TIMEOUT} seconds")
        for host in self.hosts:
            if not HOST.match(host):
                raise ValueError(f"not a plain host name: {host!r}")
        for package in self.packages:
            if not PINNED.match(package):
                raise ValueError(f"packages must be exact pins like name==1.2.3: {package!r}")
        if "_hosts" in self.params:
            raise ValueError("_hosts is reserved")
        json.dumps(dict(self.params))  # parameters must be plain JSON

    @property
    def code(self) -> str:
        params = dict(self.params, _hosts=sorted(self.hosts))
        prelude = PRELUDE.replace("__PARAMS__", repr(json.dumps(params, sort_keys=True))).replace(
            "__MARKER__", repr(RESULT_MARKER))
        return prelude + "\n" + self.body.strip() + "\n"

    @property
    def code_sha256(self) -> str:
        return hashlib.sha256(self.code.encode("utf-8")).hexdigest()

    @property
    def worst_case_usd(self) -> float:
        """What the sandbox costs if it runs to its time limit."""
        return estimate_usd(self.timeout + STARTUP_ALLOWANCE)

    @property
    def egress(self) -> list[str]:
        """Hosts the sandbox may reach: the job's own, plus PyPI when it installs packages."""
        return sorted(set(self.hosts) | (set(PACKAGE_HOSTS) if self.packages else set()))


def parse_result(stdout: str) -> dict:
    for line in reversed(stdout.splitlines()):
        if line.startswith(RESULT_MARKER):
            value = json.loads(line[len(RESULT_MARKER):])
            if not isinstance(value, dict):
                raise SandboxError("the job's result must be a JSON object")
            return value
    raise SandboxError("the job finished without a result line")


def stdout_text(execution: Any) -> str:
    logs = getattr(execution, "logs", None)
    out = getattr(logs, "stdout", None) if logs is not None else None
    if out is None:
        return ""
    return "".join(out) if isinstance(out, (list, tuple)) else str(out)


def require_key(env: str = KEY_ENV) -> None:
    if not os.environ.get(env):
        raise SandboxError(f"set {env} to your E2B API key (from the E2B dashboard) to run in a sandbox")


def default_factory(job: SandboxJob):  # pragma: no cover - needs a live E2B account
    try:
        from e2b_code_interpreter import Sandbox
    except ImportError as exc:
        raise SandboxError('install the E2B extra: pip install "financial-evidence[e2b]"') from exc
    options = {"timeout": job.timeout + STARTUP_ALLOWANCE, "metadata": {"job": job.name, "code_sha256": job.code_sha256[:16]}}
    if hasattr(Sandbox, "create"):  # e2b-code-interpreter 2.x
        network = {"allow_out": job.egress, "deny_out": ["0.0.0.0/0"]} if job.egress else {"deny_out": ["0.0.0.0/0"]}
        return Sandbox.create(network=network, **options)
    return Sandbox(timeout=options["timeout"], metadata=options["metadata"])


def _envelope(job: SandboxJob, result: dict, executed_in: str, started: str, sandbox_id=None, seconds=None) -> dict:
    envelope = {
        "schema": SCHEMA,
        "job": job.name,
        "code_sha256": job.code_sha256,
        "params": dict(job.params),
        "hosts": list(job.hosts),
        "packages": list(job.packages),
        "executed_in": executed_in,
        "sandbox_id": sandbox_id,
        "started_utc": started,
        "finished_utc": datetime.now(timezone.utc).isoformat(),
        "result": result,
        "limitations": LIMITATIONS,
    }
    if seconds is not None:
        envelope["usage"] = {"seconds": round(seconds, 1), "estimated_usd": round(estimate_usd(seconds), 6),
                             "assumes": f"{DEFAULT_CPUS} vCPU and {DEFAULT_MEMORY_MB} MiB at the listed rates"}
    return envelope


def run_job(job: SandboxJob, *, sandbox_factory: Callable[[SandboxJob], Any] | None = None) -> dict:
    """Run a job in a fresh E2B sandbox. The sandbox is killed on every path."""
    if sandbox_factory is None:
        require_key()
    started, clock = datetime.now(timezone.utc).isoformat(), time.monotonic()
    sandbox = (sandbox_factory or default_factory)(job)
    try:
        if job.packages:
            commands = getattr(sandbox, "commands", None)
            if commands is None:
                raise SandboxError("this sandbox cannot install packages")
            command = "pip install --quiet --disable-pip-version-check " + " ".join(shlex.quote(p) for p in job.packages)
            try:
                outcome = commands.run(command, timeout=min(job.timeout, 600))
            except Exception as exc:  # the client raises on a non-zero exit instead of returning it
                if not hasattr(exc, "exit_code"):
                    raise
                outcome = exc
            if getattr(outcome, "exit_code", 0) not in (0, None):
                raise SandboxError(f"package install failed with exit code {outcome.exit_code}")
        # Without its own timeout the client stops any run after 300 seconds.
        execution = sandbox.run_code(job.code, timeout=job.timeout)
        error = getattr(execution, "error", None)
        if error:
            raise SandboxError(f"sandbox run failed: {getattr(error, 'name', error)}")
        result = parse_result(stdout_text(execution))
    finally:
        sandbox.kill()
    return _envelope(job, result, "e2b-sandbox", started, getattr(sandbox, "sandbox_id", None),
                     time.monotonic() - clock)


def run_local(job: SandboxJob, *, python: str | None = None) -> dict:
    """Run the same code in an isolated local subprocess (dry runs, offline tests).

    This gives no sandbox isolation: use it for code you have read, and for
    jobs whose hosts this machine may reach. Packages must already be installed.
    """
    started = datetime.now(timezone.utc).isoformat()
    with tempfile.TemporaryDirectory(prefix="finev-job-") as folder:
        script = Path(folder) / "job.py"
        script.write_text(job.code, encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if key != KEY_ENV}
        try:
            done = subprocess.run([python or sys.executable, "-I", str(script)], cwd=folder, env=env,
                                  capture_output=True, text=True, timeout=job.timeout)
        except subprocess.TimeoutExpired as exc:
            raise SandboxError(f"job ran longer than {job.timeout} s") from exc
    if done.returncode != 0:
        tail = (done.stderr or "").strip().splitlines()[-1:] or ["no error text"]
        raise SandboxError(f"job failed: {tail[0][:300]}")
    return _envelope(job, parse_result(done.stdout), "local-subprocess", started)
