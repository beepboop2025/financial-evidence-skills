"""Run LiquiLens bank reviews inside an E2B sandbox.

The sandbox fetches public, keyless LiquiLens records, recomputes a small
asset-quality table and returns it with a SHA-256 receipt for every source
response. Nothing runs on the caller's machine except this thin client.

Requires ``pip install e2b-code-interpreter`` and an ``E2B_API_KEY`` in the
environment. LiquiLens reads need no key.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Iterable

LIQUILENS_INSTITUTIONS = "https://api.liquilens.in/api/experimental/v1/banking/institutions"
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
MAX_SLUGS = 25
RESULT_MARKER = "LIQUILENS_E2B_RESULT="

_REVIEW_TEMPLATE = r'''
import hashlib, json
from datetime import datetime, timezone
from urllib.request import Request, urlopen

BASE = {base!r}
rows = []
for slug in {slugs!r}:
    url = f"{{BASE}}/{{slug}}"
    row = {{"slug": slug, "url": url}}
    try:
        req = Request(url, headers={{"Accept": "application/json", "User-Agent": "LiquiLens-E2B-Review/1.0"}})
        with urlopen(req, timeout=20) as resp:
            raw = resp.read()
        data = json.loads(raw.decode("utf-8"))
        metrics = data.get("metrics") or {{}}
        def observed(key):
            item = metrics.get(key) or {{}}
            return item.get("value") if item.get("status") == "observed" else None
        row.update({{
            "name": data.get("name"),
            "sector": data.get("sector"),
            "period_end": data.get("period_end"),
            "metrics": {{k: observed(k) for k in ("gnpa_pct", "nnpa_pct", "crar_pct", "casa_pct")}},
            "deposit_insurance": (data.get("deposit_insurance") or {{}}).get("status"),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "retrieved_utc": datetime.now(timezone.utc).isoformat(),
            "status": "ok",
        }})
    except Exception as exc:  # keep the gap visible, never fill it
        row.update({{"status": "unavailable", "error": type(exc).__name__}})
    rows.append(row)
print({marker!r} + json.dumps({{"rows": rows}}))
'''


def validate_slugs(slugs: Iterable[str]) -> list[str]:
    """Return the slugs if every one is a plain LiquiLens institution slug."""
    cleaned = [s.strip().lower() for s in slugs]
    if not cleaned:
        raise ValueError("give at least one institution slug")
    if len(cleaned) > MAX_SLUGS:
        raise ValueError(f"at most {MAX_SLUGS} institutions per sandbox run")
    bad = [s for s in cleaned if not SLUG.match(s)]
    if bad:
        raise ValueError(f"not a LiquiLens institution slug: {bad}")
    return cleaned


def build_review_code(slugs: Iterable[str]) -> str:
    """Python source that the sandbox runs for a bank review."""
    return _REVIEW_TEMPLATE.format(base=LIQUILENS_INSTITUTIONS, slugs=validate_slugs(slugs), marker=RESULT_MARKER)


def _stdout_text(execution: Any) -> str:
    logs = getattr(execution, "logs", None)
    out = getattr(logs, "stdout", None) if logs is not None else None
    if out is None:
        return ""
    return "".join(out) if isinstance(out, (list, tuple)) else str(out)


def parse_result(stdout: str) -> dict:
    for line in reversed(stdout.splitlines()):
        if line.startswith(RESULT_MARKER):
            return json.loads(line[len(RESULT_MARKER):])
    raise RuntimeError("sandbox finished without a LiquiLens result")


def _default_factory(timeout: int):
    try:
        from e2b_code_interpreter import Sandbox
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise RuntimeError("install the E2B extra: pip install e2b-code-interpreter") from exc
    return Sandbox(timeout=timeout)


def run_bank_review(
    slugs: Iterable[str],
    *,
    timeout: int = 120,
    sandbox_factory: Callable[[int], Any] | None = None,
) -> dict:
    """Recompute a LiquiLens asset-quality table inside a fresh E2B sandbox.

    The sandbox is always shut down, also when the run fails. Each row keeps
    its source URL, retrieval time and SHA-256 receipt; an institution that
    could not be read stays in the table as ``unavailable``.
    """
    code = build_review_code(slugs)
    sandbox = (sandbox_factory or _default_factory)(timeout)
    try:
        execution = sandbox.run_code(code)
        error = getattr(execution, "error", None)
        if error:
            raise RuntimeError(f"sandbox run failed: {getattr(error, 'name', error)}")
        result = parse_result(_stdout_text(execution))
    finally:
        sandbox.kill()
    result["executed_in"] = "e2b-sandbox"
    result["limitations"] = (
        "Research screen over public filings, not a credit rating or investment advice. "
        "Missing metrics stay missing."
    )
    return result


# Tool definition that agent frameworks (OpenAI, Anthropic, LangChain) can register.
TOOL_SPEC = {
    "name": "liquilens_sandbox_bank_review",
    "description": (
        "Recompute a source-dated asset-quality table (GNPA, NNPA, CRAR, CASA) for named Indian banks "
        "in an isolated E2B sandbox from public LiquiLens records. Returns one row per bank with a "
        "SHA-256 receipt; unavailable banks stay listed. Research only, not a rating."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "slugs": {
                "type": "array",
                "items": {"type": "string", "pattern": SLUG.pattern},
                "minItems": 1,
                "maxItems": MAX_SLUGS,
                "description": "LiquiLens institution slugs, for example au-sfb or cosmos-ucb.",
            }
        },
        "required": ["slugs"],
        "additionalProperties": False,
    },
}


def handle_tool_call(arguments: dict, **kwargs) -> dict:
    return run_bank_review(arguments["slugs"], **kwargs)


if __name__ == "__main__":  # pragma: no cover
    import sys

    print(json.dumps(run_bank_review(sys.argv[1:] or ["cosmos-ucb"]), indent=2))
