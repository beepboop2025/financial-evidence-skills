"""Registry of named sandbox jobs.

Each job builder validates its parameters before any code exists, so a bad
slug or URL is refused on the caller's machine and never reaches a sandbox.
Other modules add jobs with ``@register``; ``build(name, **params)`` returns a
``SandboxJob`` ready for ``run_job`` or ``run_local``.

An installed package can add its own jobs by declaring a module in the
``financial_evidence.e2b_jobs`` entry-point group; that module is imported the
first time the registry is read and registers its jobs with ``@register``.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable

from .runner import SandboxJob

LIQUILENS_HOST = "api.liquilens.in"
LIQUILENS_INSTITUTIONS = f"https://{LIQUILENS_HOST}/api/experimental/v1/banking/institutions"
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,99}$")


@dataclass(frozen=True)
class JobSpec:
    name: str
    description: str
    params: dict[str, str]  # parameter name -> "list", "str", "int", "float" or "bool"
    builder: Callable[..., SandboxJob]


REGISTRY: dict[str, JobSpec] = {}


def register(name: str, description: str, params: dict[str, str]):
    def wrap(builder):
        if name in REGISTRY:
            raise ValueError(f"job {name} is already registered")
        REGISTRY[name] = JobSpec(name, description, params, builder)
        return builder
    return wrap


def get(name: str) -> JobSpec:
    _load_job_extensions()
    try:
        return REGISTRY[name]
    except KeyError:
        raise KeyError(f"unknown job {name!r}; known jobs: {', '.join(sorted(REGISTRY))}") from None


def list_jobs() -> list[dict[str, Any]]:
    _load_job_extensions()
    return [{"name": spec.name, "description": spec.description, "params": spec.params}
            for spec in sorted(REGISTRY.values(), key=lambda item: item.name)]


def build(name: str, **params) -> SandboxJob:
    spec = get(name)
    unknown = set(params) - set(spec.params)
    if unknown:
        raise ValueError(f"job {name} does not take {sorted(unknown)}")
    return spec.builder(**params)


def clean_slugs(values, *, limit: int = 25) -> list[str]:
    """Plain LiquiLens institution slugs, de-duplicated in order."""
    if isinstance(values, str):
        values = [values]
    cleaned = list(dict.fromkeys(str(value).strip().lower() for value in values or []))
    if not cleaned:
        raise ValueError("give at least one institution slug")
    if len(cleaned) > limit:
        raise ValueError(f"at most {limit} institutions per run")
    bad = [value for value in cleaned if not SLUG.match(value)]
    if bad:
        raise ValueError(f"not a LiquiLens institution slug: {bad}")
    return cleaned


JOB_ENTRY_POINT_GROUP = "financial_evidence.e2b_jobs"
_EXTENSIONS_LOADED = False


def _load_job_extensions():
    """Import job modules that installed packages declare in JOB_ENTRY_POINT_GROUP."""
    global _EXTENSIONS_LOADED
    if _EXTENSIONS_LOADED:
        return
    _EXTENSIONS_LOADED = True
    from . import clean_install  # noqa: F401  registers its job; imported here because it imports this module
    from importlib.metadata import entry_points

    for entry in entry_points(group=JOB_ENTRY_POINT_GROUP):
        entry.load()


BANK_REVIEW = r'''
rows = []
for slug in PARAMS["slugs"]:
    url = PARAMS["base"] + "/" + slug
    row = {"slug": slug, "url": url}
    try:
        data, receipt = fetch_json(url)
        metrics = data.get("metrics") or {}

        def observed(key):
            item = metrics.get(key) or {}
            return item.get("value") if item.get("status") == "observed" else None

        row.update({
            "name": data.get("name"),
            "sector": data.get("sector"),
            "period_end": data.get("period_end"),
            "metrics": {key: observed(key) for key in ("gnpa_pct", "nnpa_pct", "crar_pct", "casa_pct")},
            "bases": {key: (metrics.get(key) or {}).get("basis") for key in ("gnpa_pct", "nnpa_pct", "crar_pct")},
            "deposit_insurance": (data.get("deposit_insurance") or {}).get("status"),
            "receipt": receipt,
            "status": "ok",
        })
    except Exception as exc:  # keep the gap visible, never fill it
        row.update({"status": "unavailable", "error": type(exc).__name__})
    rows.append(row)
emit({"rows": rows})
'''


@register("bank_review", "Source-dated GNPA, NNPA, CRAR and CASA for named Indian banks, one receipt per record.",
          {"slugs": "list"})
def bank_review(slugs: list[str] | str) -> SandboxJob:
    return SandboxJob(
        name="bank_review",
        body=BANK_REVIEW,
        params={"slugs": clean_slugs(slugs), "base": LIQUILENS_INSTITUTIONS},
        hosts=(LIQUILENS_HOST,),
        timeout=180,
        description=REGISTRY["bank_review"].description,
    )
