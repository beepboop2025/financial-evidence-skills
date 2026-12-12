"""Shipped watchlist presets: rules and thresholds kept as data, rendered into ``liquilens.watchlist.v1``.

A preset file (``liquilens.watchlist-preset.v1``) holds a complete watchlist with
default thresholds, a ``parameters`` block that says which rule value each
threshold sets, and a ``series`` block that declares the statement scope and
unit each metric must have before two periods may be compared.

``render`` applies parameter overrides and an institution list and returns a
watchlist that ``load_watchlist`` has accepted. Thresholds never live in code.
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

from ..watch import RULE_ID, load_watchlist

SCHEMA = "liquilens.watchlist-preset.v1"
PRESET_DIR = Path(__file__).resolve().parent
NAME = RULE_ID
SCOPES = ("standalone", "consolidated")
COMPARISONS = ("previous_quarter_end",)
TOP_FIELDS = {"schema", "preset", "title", "description", "comparison", "series", "parameters",
              "default_institutions", "watchlist"}
SERIES_FIELDS = {"concept", "label", "statement_scope", "unit", "seed_metric_names"}
PARAMETER_FIELDS = {"default", "unit", "min", "max", "binds", "note", "source", "source_status"}


def available():
    """Names of the presets shipped with the package."""
    return sorted(path.stem for path in PRESET_DIR.glob("*.json"))


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def load_preset(value="nbfc_quarterly"):
    """Load and check a preset by shipped name, by path, or as an already parsed object."""
    if isinstance(value, str) and NAME.match(value) and not value.endswith(".json"):
        path = PRESET_DIR / f"{value}.json"
        if not path.is_file():
            raise ValueError(f"no shipped preset named {value!r}; shipped: {available()}")
        value = path
    if isinstance(value, (str, Path)):
        value = json.loads(Path(value).read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("schema") != SCHEMA:
        raise ValueError(f"preset must declare schema {SCHEMA}")
    unknown = set(value) - TOP_FIELDS
    if unknown:
        raise ValueError(f"unknown preset fields: {sorted(unknown)}")
    if not isinstance(value.get("preset"), str) or not NAME.match(value["preset"]):
        raise ValueError("preset.preset must be a lower-case name")
    comparison = value.get("comparison") or {}
    if comparison.get("basis") not in COMPARISONS:
        raise ValueError(f"comparison.basis must be one of {COMPARISONS}")

    watchlist = load_watchlist(copy.deepcopy(value.get("watchlist")))
    if watchlist.get("delivery"):
        raise ValueError("a preset carries no delivery block; delivery is configured per run")
    rules = {rule["id"]: rule for rule in watchlist["rules"]}

    series = value.get("series")
    if not isinstance(series, dict) or not series:
        raise ValueError("preset.series declares at least one metric series")
    seed_names = {}
    for metric_id, spec in series.items():
        if not isinstance(spec, dict) or set(spec) - SERIES_FIELDS:
            raise ValueError(f"series {metric_id}: accepts {sorted(SERIES_FIELDS)}")
        if spec.get("statement_scope") not in SCOPES:
            raise ValueError(f"series {metric_id}: statement_scope must be one of {SCOPES}")
        if not metric_id.endswith("_" + spec["statement_scope"]):
            raise ValueError(f"series {metric_id}: the id must end with its statement scope")
        if not isinstance(spec.get("unit"), str) or not spec["unit"]:
            raise ValueError(f"series {metric_id}: unit is required")
        for name in spec.get("seed_metric_names", []):
            if seed_names.setdefault(name, metric_id) != metric_id:
                raise ValueError(f"seed metric name {name!r} maps to two series")
    for rule in watchlist["rules"]:
        if rule["type"] in ("threshold", "change") and rule["metric"] not in series:
            raise ValueError(f"rule {rule['id']}: metric {rule['metric']!r} has no declared series")

    parameters = value.get("parameters") or {}
    if not isinstance(parameters, dict):
        raise ValueError("preset.parameters must be an object")
    bound = set()
    for name, spec in parameters.items():
        if not NAME.match(name) or not isinstance(spec, dict) or set(spec) - PARAMETER_FIELDS:
            raise ValueError(f"parameter {name!r}: accepts {sorted(PARAMETER_FIELDS)}")
        default = _finite(spec.get("default"), f"parameter {name} default")
        low, high = _finite(spec.get("min"), f"parameter {name} min"), _finite(spec.get("max"), f"parameter {name} max")
        if not low <= default <= high:
            raise ValueError(f"parameter {name}: default {default} is outside {low} to {high}")
        binds = spec.get("binds")
        if not isinstance(binds, list) or not binds:
            raise ValueError(f"parameter {name}: binds names at least one rule")
        for bind in binds:
            rule = rules.get(bind.get("rule")) if isinstance(bind, dict) else None
            if rule is None or "value" not in rule or bind.get("scale") not in (1, -1):
                raise ValueError(f"parameter {name}: each bind names a rule with a value and a scale of 1 or -1")
            if rule["id"] in bound:
                raise ValueError(f"rule {rule['id']} is set by two parameters")
            bound.add(rule["id"])
            if not math.isclose(float(rule["value"]), default * bind["scale"], abs_tol=1e-12):
                raise ValueError(f"rule {rule['id']}: value {rule['value']} does not match parameter {name} "
                                 f"default {default} x {bind['scale']}")
    return value


def defaults(preset):
    return {name: float(spec["default"]) for name, spec in preset.get("parameters", {}).items()}


def render(preset, *, institutions=None, params=None, name=None, delivery=None):
    """A checked ``liquilens.watchlist.v1`` from a preset, with overrides applied."""
    preset = load_preset(preset)
    watchlist = copy.deepcopy(preset["watchlist"])
    effective = defaults(preset)
    for key, raw in (params or {}).items():
        spec = preset["parameters"].get(key)
        if spec is None:
            raise ValueError(f"unknown parameter {key!r}; this preset takes {sorted(preset['parameters'])}")
        value = _finite(raw, f"parameter {key}")
        if not float(spec["min"]) <= value <= float(spec["max"]):
            raise ValueError(f"parameter {key}: {value} is outside {spec['min']} to {spec['max']}")
        effective[key] = value
    by_id = {rule["id"]: rule for rule in watchlist["rules"]}
    for key, spec in preset["parameters"].items():
        for bind in spec["binds"]:
            by_id[bind["rule"]]["value"] = effective[key] * bind["scale"] + 0.0
    if institutions is not None:
        watchlist["institutions"] = list(institutions)
    if name is not None:
        watchlist["name"] = name
    if delivery is not None:
        watchlist["delivery"] = dict(delivery)
    return load_watchlist(watchlist), effective


__all__ = ["SCHEMA", "available", "defaults", "load_preset", "render"]
