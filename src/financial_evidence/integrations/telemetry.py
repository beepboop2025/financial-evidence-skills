"""Opt-in, anonymous usage events sent to PostHog.

Off unless POSTHOG_API_KEY is set, and off whenever DO_NOT_TRACK=1. Only three
event names and five properties can ever leave the machine; anything else is
dropped before the request is built. Parameters, institution slugs, URLs and
results are never sent. Each process gets a random anonymous id unless the
caller passes one, and events ask PostHog not to build a person profile or
look up a location.

  POSTHOG_API_KEY  the project API key (starts with phc_), never a personal key
  POSTHOG_HOST     optional; default https://us.i.posthog.com, or
                   https://eu.i.posthog.com for the EU cloud

Plain HTTPS through the standard library; the PostHog SDK is not needed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
import re
from typing import Any, Callable, Mapping
import uuid

from ..e2b.runner import NAME
from .common import IntegrationError, https_base, read_env, result_rows

SERVICE = "telemetry"
REQUIRED = ("POSTHOG_API_KEY",)
OPTIONAL = ("POSTHOG_HOST",)
DEFAULT_HOST = "https://us.i.posthog.com"
CAPTURE_PATH = "/i/v0/e/"
EVENTS = frozenset({"sandbox_run", "demo_view", "packet_built"})
EXECUTED_IN = frozenset({"e2b-sandbox", "local-subprocess"})
STATUSES = frozenset({"ok", "partial", "unavailable", "error", "skipped"})
DISTINCT_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _count(value: Any, ceiling: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= ceiling


# Property name -> check its value must pass. Anything not listed here is dropped.
PROPERTIES: dict[str, Callable[[Any], bool]] = {
    "job": lambda value: isinstance(value, str) and bool(NAME.match(value)),
    "executed_in": lambda value: value in EXECUTED_IN,
    "duration_ms": lambda value: _count(value, 86_400_000),
    "status": lambda value: value in STATUSES,
    "count": lambda value: _count(value, 1_000_000),
}
# Sent with every event: no person profile, no GeoIP lookup.
PRIVACY = {"$process_person_profile": False, "$geoip_disable": True}

_PROCESS_ID: str | None = None


def anonymous_id() -> str:
    """A random id for this process only. Not derived from the machine or the user."""
    global _PROCESS_ID
    if _PROCESS_ID is None:
        _PROCESS_ID = uuid.uuid4().hex
    return _PROCESS_ID


@dataclass(frozen=True)
class TelemetryConfig:
    api_key: str = field(repr=False)
    host: str = DEFAULT_HOST

    @property
    def capture_url(self) -> str:
        return self.host + CAPTURE_PATH


def _do_not_track(env: Mapping[str, str]) -> bool:
    return (env.get("DO_NOT_TRACK") or "").strip().lower() in ("1", "true", "yes")


def config_from_env(environ: Mapping[str, str] | None = None) -> TelemetryConfig | None:
    env = os.environ if environ is None else environ
    if _do_not_track(env):
        return None
    values = read_env(SERVICE, REQUIRED, OPTIONAL, env)
    if values is None:
        return None
    key = values["POSTHOG_API_KEY"]
    if key.startswith("phx_"):
        raise IntegrationError("POSTHOG_API_KEY looks like a personal API key; use the project API key (phc_...)")
    host = https_base(values.get("POSTHOG_HOST") or DEFAULT_HOST, "POSTHOG_HOST")
    return TelemetryConfig(key, host)


def enabled(environ: Mapping[str, str] | None = None) -> bool:
    return config_from_env(environ) is not None


def clean_properties(properties: Mapping[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    """Keep allow-listed properties whose values pass their check. Returns (kept, dropped names)."""
    kept: dict[str, Any] = {}
    dropped: list[str] = []
    for name, value in (properties or {}).items():
        if value is None:
            continue
        check = PROPERTIES.get(name)
        if check is not None and check(value):
            kept[name] = value
        else:
            dropped.append(str(name)[:40])
    return kept, sorted(dropped)


@dataclass(frozen=True)
class CaptureResult:
    sent: bool
    event: str | None
    properties: dict[str, Any]
    dropped: list[str]
    reason: str = ""


def build_payload(event: str, properties: Mapping[str, Any], *, api_key: str, distinct_id: str | None = None,
                  timestamp: str | None = None) -> dict[str, Any]:
    """The exact JSON body for PostHog's capture endpoint. Properties must already be clean."""
    if event not in EVENTS:
        raise IntegrationError(f"event {event!r} is not allow-listed")
    if distinct_id is not None and not DISTINCT_ID.match(distinct_id):
        raise IntegrationError("distinct_id must be 8 to 64 letters, digits, _ or - (an opaque id, never an email)")
    return {
        "api_key": api_key,
        "event": event,
        "distinct_id": distinct_id or anonymous_id(),
        "properties": {**PRIVACY, **properties},
        "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
    }


def _post(url: str, body: bytes, headers: Mapping[str, str]) -> int:
    from urllib.request import Request, urlopen

    request = Request(url, data=body, method="POST", headers=dict(headers))
    with urlopen(request, timeout=5) as response:
        return int(getattr(response, "status", 200))


def capture(event: str, properties: Mapping[str, Any] | None = None, *, distinct_id: str | None = None,
            environ: Mapping[str, str] | None = None,
            transport: Callable[[str, bytes, Mapping[str, str]], int] | None = None) -> CaptureResult:
    """Send one allow-listed event if telemetry is on. Never raises on a network failure."""
    kept, dropped = clean_properties(properties)
    if event not in EVENTS:
        return CaptureResult(False, None, {}, sorted(dropped + list(kept)), "event not allow-listed, dropped")
    config = config_from_env(environ)
    if config is None:
        return CaptureResult(False, event, kept, dropped, "off")
    payload = build_payload(event, kept, api_key=config.api_key, distinct_id=distinct_id)
    body = json.dumps(payload, sort_keys=True).encode("utf-8")
    try:
        status = (transport or _post)(config.capture_url, body, {"Content-Type": "application/json"})
    except Exception as exc:  # telemetry must never break a research run
        return CaptureResult(False, event, kept, dropped, f"not sent: {type(exc).__name__}")
    if not 200 <= status < 300:
        return CaptureResult(False, event, kept, dropped, f"not sent: HTTP {status}")
    return CaptureResult(True, event, kept, dropped, "sent")


def _duration_ms(envelope: Mapping[str, Any]) -> int | None:
    try:
        started = datetime.fromisoformat(str(envelope["started_utc"]).replace("Z", "+00:00"))
        finished = datetime.fromisoformat(str(envelope["finished_utc"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return None
    millis = int((finished - started).total_seconds() * 1000)
    return millis if millis >= 0 else None


def event_from_envelope(envelope: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """The sandbox_run event for one run: job, where it ran, how long, row status and count only."""
    rows = result_rows(envelope)
    statuses = [row.get("status") for row in rows]
    if not rows or all(status == "ok" for status in statuses):
        status = "ok"
    elif any(status == "ok" for status in statuses):
        status = "partial"
    else:
        status = "unavailable"
    properties = {
        "job": envelope.get("job"),
        "executed_in": envelope.get("executed_in"),
        "duration_ms": _duration_ms(envelope),
        "status": status,
        "count": len(rows) if rows else None,
    }
    return "sandbox_run", properties
