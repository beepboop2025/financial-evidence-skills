"""Optional integrations that turn LiquiLens's startup credits into product features.

Each one is off until its environment variables are set, imports no SDK at
import time and reads its key from the environment only:

- archive: S3-compatible content-addressed archive (Backblaze B2, Cloudflare R2)
- telemetry: opt-in anonymous usage events (PostHog)
- search_index: disclosure metadata and coverage index (Algolia)
- databricks_export: JSON Lines (and Parquet) folder for Databricks

Command line: ``python -m financial_evidence.integrations status`` and
``python -m financial_evidence.integrations publish run.json --all``.
"""

from __future__ import annotations

from typing import Mapping

from . import archive, databricks_export, search_index, telemetry
from .common import Disabled, IntegrationError, NotConfigured, check_envelope, load_envelope

SERVICES = {
    "archive": (archive.config_from_env, archive.REQUIRED),
    "search_index": (search_index.config_from_env, search_index.REQUIRED),
    "telemetry": (telemetry.config_from_env, telemetry.REQUIRED),
    "databricks_export": (databricks_export.root_from_env, (databricks_export.ENV,)),
}


def status(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """"on", "off (set ...)" or the configuration error, per integration. Never shows a value."""
    import os

    env = os.environ if environ is None else environ
    out = {}
    for name, (read, required) in SERVICES.items():
        try:
            out[name] = "on" if read(env) is not None else f"off (set {', '.join(required)})"
        except IntegrationError as exc:
            out[name] = f"misconfigured: {exc}"
    if telemetry._do_not_track(env):
        out["telemetry"] = "off (DO_NOT_TRACK is set)"
    return out


__all__ = [
    "Disabled", "IntegrationError", "NotConfigured", "archive", "check_envelope", "databricks_export",
    "load_envelope", "search_index", "status", "telemetry",
]
