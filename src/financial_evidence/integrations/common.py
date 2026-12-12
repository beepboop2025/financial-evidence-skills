"""Shared helpers for the optional credit-backed integrations.

Every integration is off until its environment variables are set. Partly set
variables are an error, so a typo never silently turns a feature off. Keys are
read from the environment only and never written to a file, a log line or a
record.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

from ..e2b.runner import NAME, SCHEMA

SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


class IntegrationError(RuntimeError):
    """An integration is misconfigured or its call failed."""


class NotConfigured(IntegrationError):
    """Some, but not all, of an integration's environment variables are set."""

    def __init__(self, service: str, missing: Iterable[str]):
        self.service = service
        self.missing = tuple(missing)
        super().__init__(f"{service} is partly configured; also set {', '.join(self.missing)}")


class Disabled(IntegrationError):
    """None of an integration's environment variables are set, so it is off."""

    def __init__(self, service: str, required: Iterable[str]):
        self.service = service
        self.required = tuple(required)
        super().__init__(f"{service} is off; set {', '.join(self.required)} to turn it on")


def read_env(service: str, required: Iterable[str], optional: Iterable[str] = (),
             environ: Mapping[str, str] | None = None) -> dict[str, str] | None:
    """Return the service's settings, None when none are set, or raise when only some are."""
    env = os.environ if environ is None else environ
    required = tuple(required)
    values = {name: (env.get(name) or "").strip() for name in required}
    if not any(values.values()):
        return None
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise NotConfigured(service, missing)
    for name in optional:
        value = (env.get(name) or "").strip()
        if value:
            values[name] = value
    return values


def canonical_json(value: Any) -> bytes:
    """Stable bytes for hashing: sorted keys, no spaces, UTF-8."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      default=str).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def check_envelope(envelope: Any) -> dict:
    """Refuse anything that is not an E2B run envelope this package understands."""
    if not isinstance(envelope, dict):
        raise IntegrationError("a run envelope must be a JSON object")
    if envelope.get("schema") != SCHEMA:
        raise IntegrationError(f"not a run envelope: schema must be {SCHEMA}")
    if not isinstance(envelope.get("job"), str) or not NAME.match(envelope["job"]):
        raise IntegrationError("run envelope has no valid job name")
    if not isinstance(envelope.get("code_sha256"), str) or not SHA256_HEX.match(envelope["code_sha256"]):
        raise IntegrationError("run envelope has no valid code_sha256")
    if not isinstance(envelope.get("started_utc"), str):
        raise IntegrationError("run envelope has no started_utc")
    if not isinstance(envelope.get("result"), dict):
        raise IntegrationError("run envelope has no result object")
    return envelope


def load_envelope(path: str | os.PathLike) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise IntegrationError(f"no such envelope file: {path}") from None
    except json.JSONDecodeError as exc:
        raise IntegrationError(f"envelope file is not JSON: {exc.msg} at line {exc.lineno}") from None
    return check_envelope(data)


def result_rows(envelope: Mapping[str, Any]) -> list[dict]:
    """The result's rows (bank_review and similar jobs), or an empty list."""
    rows = (envelope.get("result") or {}).get("rows")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def https_base(value: str, setting: str) -> str:
    """An https origin with no path, query or credentials, without a trailing slash."""
    from urllib.parse import urlsplit

    parts = urlsplit(value.strip())
    if parts.scheme != "https" or not parts.hostname:
        raise IntegrationError(f"{setting} must be an https URL, for example https://host.example")
    if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
        raise IntegrationError(f"{setting} must be a bare https origin with no path, query or user info")
    return f"https://{parts.netloc}"
