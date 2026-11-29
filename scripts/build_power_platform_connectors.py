#!/usr/bin/env python3
"""Build Microsoft Power Platform custom connector files for the lab's public research services.

Source: integrations/power-platform/<id>/connector.json.
Output per connector, under integrations/power-platform/<id>/connector/: apiDefinition.swagger.json
(OpenAPI 2.0 with Microsoft's connector extensions), apiProperties.json, intro.md and readme.md. The two
Markdown files carry the same text: Partner Center packages read intro.md, the PowerPlatformConnectors
repository reads readme.md. icon.png is drawn by --render-icon (needs Pillow) and checked offline by the tests.

    python3 scripts/build_power_platform_connectors.py                    # write outputs
    python3 scripts/build_power_platform_connectors.py --check            # fail if outputs are stale
    python3 scripts/build_power_platform_connectors.py --render-icon      # redraw icon.png (Pillow)
    python3 scripts/build_power_platform_connectors.py --spec-from FILE   # record the service's OpenAPI facts
    python3 scripts/build_power_platform_connectors.py --shapes-from DIR  # record value-free response shapes

Each connector is anonymous (empty securityDefinitions and connectionParameters) and read-only. Nothing here
signs in, calls a service, submits or publishes anything; --spec-from and --shapes-from read saved files.
"""
from __future__ import annotations

import argparse
import copy
import datetime
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "integrations" / "power-platform"
OUTPUT_DIR = "connector"
SPEC_FACTS = "service-openapi-facts.json"
LIVE_SHAPES = "live-shapes.json"
SHAPE_DEPTH = 7

# The lab's claim rules for every user-visible string (Seiche brief, 29 Nov 2026). Tests import this list.
FORBIDDEN_TEXT = [
    (re.compile(r"\bpredict(s|ed|ion|ions|ive)?\b", re.I), "forecast claim"),
    (re.compile(r"early warning", re.I), "forecast claim"),
    (re.compile(r"\bguarantee(s|d)?\b", re.I), "guarantee"),
    (re.compile(r"\b(best|leading|world-class|amazing)\b", re.I), "superlative"),
    (re.compile(r"\bpartner(s|ed|ship|ships)?\b", re.I), "affiliation claim"),
    (re.compile(r"\b(certified|certification|certify)\b", re.I), "affiliation claim"),
    (re.compile(r"\bendorse(d|s|ment)?\b", re.I), "affiliation claim"),
    (re.compile("[" + chr(0x2013) + chr(0x2014) + "]"), "en or em dash"),
    (re.compile("[" + chr(0x200B) + "-" + chr(0x200F) + chr(0x2060) + chr(0xFEFF) + "]"), "hidden character"),
    (re.compile("[^" + chr(0x00) + "-" + chr(0x7F) + "]"), "non-ASCII character"),
]


def lint(text: str) -> list[str]:
    """Return the names of the lab claim rules that a user-visible string breaks."""
    return [label for pattern, label in FORBIDDEN_TEXT if pattern.search(text)]


def connector_dirs() -> list[Path]:
    return sorted(path.parent for path in BASE.glob("*/connector.json"))


def load(directory: Path) -> dict:
    return json.loads((directory / "connector.json").read_text(encoding="utf-8"))


# ---- response schemas -------------------------------------------------------------------------------

def field_schema(spec, fragments: dict) -> dict:
    """Expand one compact field entry: [type, title, description(, fields)] or a raw Swagger schema."""
    if isinstance(spec, dict):
        return copy.deepcopy(spec)
    kind, title, description, *rest = spec
    nullable = kind.endswith("?")
    kind = kind.rstrip("?")
    schema: dict = {}
    if kind.endswith("[]"):
        item = kind[:-2]
        schema.update({"type": "array", "x-ms-summary": title, "description": description})
        if item == "object":
            items: dict = {"type": "object"}
            if rest and rest[0]:
                items["properties"] = expand(rest[0], fragments)
            schema["items"] = items
        else:
            schema["items"] = {"type": item}
    else:
        schema.update({"type": kind, "x-ms-summary": title, "description": description})
        if kind == "object" and rest and rest[0]:
            schema["properties"] = expand(rest[0], fragments)
    if nullable:
        schema["x-nullable"] = True
    return schema


def expand(fields: dict, fragments: dict) -> dict:
    """Expand a field map, splicing named fragments where an "@include" key stands."""
    out: dict = {}

    def put(name, spec):
        if name in out:
            raise ValueError(f"field {name} is declared twice")
        out[name] = field_schema(spec, fragments)

    for name, spec in fields.items():
        if name == "@include":
            for fragment in spec:
                for inner, inner_spec in fragments[fragment].items():
                    put(inner, inner_spec)
        else:
            put(name, spec)
    return out


# ---- the Microsoft files --------------------------------------------------------------------------

def operation(op: dict, fragments: dict) -> dict:
    parameters = []
    for parameter in op["parameters"]:
        parameter = copy.deepcopy(parameter)
        if parameter["in"] == "path":
            # Microsoft's validator (PathParameterMissingEncoding) asks path parameters to state encoding.
            parameter.setdefault("x-ms-url-encoding", "single")
        parameters.append(parameter)
    response = {"type": "object", "properties": expand(op["response"]["fields"], fragments)}
    responses = {"200": {"description": op["response"]["description"], "schema": response}}
    for code, text in op["errors"].items():
        responses[code] = {"description": text}
    return {
        "operationId": op["operationId"],
        "summary": op["summary"],
        "description": op["description"],
        "x-ms-visibility": op["visibility"],
        "produces": ["application/json"],
        "parameters": parameters,
        "responses": responses,
    }


def swagger(source: dict) -> dict:
    connector = source["connector"]
    paths: dict = {}
    for op in source["operations"]:
        paths.setdefault(op["path"], {})[op["method"]] = operation(op, source["fragments"])
    return {
        "swagger": "2.0",
        "info": {
            "title": connector["title"],
            "description": connector["description"],
            "version": connector["version"],
            "contact": connector["contact"],
        },
        "host": connector["host"],
        "basePath": connector["base_path"],
        "schemes": ["https"],
        "consumes": ["application/json"],
        "produces": ["application/json"],
        "paths": paths,
        "securityDefinitions": {},
        "security": [],
        "x-ms-connector-metadata": [
            {"propertyName": "Website", "propertyValue": connector["website"]},
            {"propertyName": "Privacy policy", "propertyValue": connector["privacy_policy"]},
            {"propertyName": "Categories", "propertyValue": ";".join(connector["categories"])},
        ],
    }


def api_properties(source: dict) -> dict:
    connector = source["connector"]
    return {
        "properties": {
            "connectionParameters": {},
            "iconBrandColor": connector["icon_brand_color"],
            "capabilities": connector["capabilities"],
            "publisher": connector["publisher"],
            "stackOwner": connector["stack_owner"],
        }
    }


def intro(source: dict) -> str:
    """The connector documentation, following Microsoft's certified-connector readme template."""
    connector, docs = source["connector"], source["docs"]
    out = [f"# {connector['title']}", "", docs["intro"], "",
           f"## Publisher: {connector['publisher']}", "", "## Prerequisites", ""]
    out += [f"- {line}" for line in docs["prerequisites"]]
    out += ["", "## Supported Operations", ""]
    for op in source["operations"]:
        out += [f"### {op['summary']}", "", op["description"], ""]
        if op["parameters"]:
            for parameter in op["parameters"]:
                need = "required" if parameter.get("required") else "optional"
                out.append(f"- **{parameter['x-ms-summary']}** ({need}): {parameter['description']}")
        else:
            out.append("- No inputs.")
        out.append("")
    out += ["## Obtaining Credentials", "", docs["credentials"], "", "## Getting Started", ""]
    out += [f"{number}. {line}" for number, line in enumerate(docs["getting_started"], 1)]
    out += ["", "## Known Issues and Limitations", ""]
    out += [f"- {line}" for line in docs["limitations"]]
    out += ["", "## Frequently Asked Questions", ""]
    for question, answer in docs["faq"]:
        out += [f"### {question}", "", answer, ""]
    out += ["## Deployment Instructions", ""]
    out += [f"{number}. {line}" for number, line in enumerate(docs["deployment"], 1)]
    out += ["", "## Resources", ""]
    out += [f"- {label}: {url}" for label, url in docs["resources"]]
    return "\n".join(out) + "\n"


def encode(value) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=True) + "\n").encode("ascii")


def build(directory: Path, source: dict) -> dict[Path, bytes]:
    out = directory / OUTPUT_DIR
    text = intro(source).encode("ascii")
    files = {
        out / "apiDefinition.swagger.json": encode(swagger(source)),
        out / "apiProperties.json": encode(api_properties(source)),
        out / "intro.md": text,
        out / "readme.md": text,
    }
    for path, data in files.items():
        problems = lint(data.decode("ascii"))
        if problems:
            raise ValueError(f"{path.relative_to(ROOT)} breaks the claim rules: {sorted(set(problems))}")
    return files


# ---- recorded facts (read from saved files; no network) ----------------------------------------------

def spec_facts(spec: dict, url: str, read_at: str) -> dict:
    """The structural facts of an OpenAPI 3.1 document that the connector tests compare against."""
    keys = ("type", "minimum", "maximum", "minLength", "maxLength", "pattern", "enum", "default", "format")
    paths = {}
    for path, item in sorted(spec["paths"].items()):
        for method, op in sorted(item.items()):
            if method not in {"get", "post", "put", "patch", "delete"}:
                continue
            parameters = []
            for parameter in op.get("parameters", []):
                schema = parameter.get("schema", {})
                facts = {"name": parameter["name"], "in": parameter["in"],
                         "required": bool(parameter.get("required", False))}
                facts.update({key: schema[key] for key in keys if key in schema})
                parameters.append(facts)
            paths.setdefault(path, {})[method] = {
                "operationId": op.get("operationId"),
                "unavailable": (op.get("summary") or "").startswith("Unavailable"),
                "parameters": parameters,
                "responses": sorted(op.get("responses", {})),
            }
    return {
        "schema": "liquilens.openapi-facts.v1",
        "note": "Structural facts of the service's own OpenAPI document (paths, methods, parameters, response "
                "codes and whether a route is marked unavailable). Regenerate with --spec-from.",
        "source": url,
        "openapi": spec.get("openapi"),
        "service_version": spec.get("info", {}).get("version"),
        "read_at": read_at,
        "paths": paths,
    }


def json_type(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def merge_shape(node: dict | None, value, depth: int = 0) -> dict:
    """Fold one JSON value into a value-free shape: field names and JSON types only."""
    node = node if node is not None else {"types": []}
    kind = json_type(value)
    if kind not in node["types"]:
        node["types"] = sorted(node["types"] + [kind])
    if depth >= SHAPE_DEPTH:
        return node
    if kind == "object":
        properties = node.setdefault("properties", {})
        for name, inner in value.items():
            properties[name] = merge_shape(properties.get(name), inner, depth + 1)
    elif kind == "array":
        for inner in value:
            node["items"] = merge_shape(node.get("items"), inner, depth + 1)
    return node


def compact_shape(node: dict):
    """A leaf becomes its type list as one string ("null|string"); containers keep their children."""
    types = "|".join(node["types"])
    if "properties" not in node and "items" not in node:
        return types
    out: dict = {"types": types}
    if "properties" in node:
        out["properties"] = {name: compact_shape(inner) for name, inner in node["properties"].items()}
    if "items" in node:
        out["items"] = compact_shape(node["items"])
    return out


def live_shapes(source: dict, directory: Path, captured_at: str) -> dict:
    operations = {}
    for op in source["operations"]:
        body = json.loads((directory / f"{op['operationId']}.json").read_text(encoding="utf-8"))
        operations[op["operationId"]] = {"request": f"GET {op['sample']}",
                                         "shape": compact_shape(merge_shape(None, body))}
    return {
        "schema": "liquilens.live-shapes.v1",
        "note": "Value-free shapes of live responses: field names and JSON types only, no values. A leaf is "
                "its JSON types joined by |; every array element is folded into one item shape; nesting "
                f"stops at depth {SHAPE_DEPTH}. Regenerate with --shapes-from.",
        "host": source["connector"]["host"],
        "captured_at": captured_at,
        "operations": operations,
    }


# ---- icon ---------------------------------------------------------------------------------------------

def path_points(path: str, steps: int = 240) -> list[tuple[float, float]]:
    """Sample an SVG path made of one M and cubic C segments."""
    tokens = re.findall(r"[MC]|-?\d+(?:\.\d+)?", path)
    points: list[tuple[float, float]] = []
    current = (0.0, 0.0)
    index = 0
    while index < len(tokens):
        command = tokens[index]
        index += 1
        if command == "M":
            current = (float(tokens[index]), float(tokens[index + 1]))
            index += 2
            points.append(current)
        elif command == "C":
            c1 = (float(tokens[index]), float(tokens[index + 1]))
            c2 = (float(tokens[index + 2]), float(tokens[index + 3]))
            end = (float(tokens[index + 4]), float(tokens[index + 5]))
            index += 6
            for step in range(1, steps + 1):
                t = step / steps
                u = 1 - t
                points.append(tuple(u ** 3 * p0 + 3 * u * u * t * p1 + 3 * u * t * t * p2 + t ** 3 * p3
                                    for p0, p1, p2, p3 in zip(current, c1, c2, end)))
            current = end
        else:
            raise ValueError(f"unsupported path command {command}")
    return points


def render_icon(directory: Path, source: dict) -> Path:
    from PIL import Image, ImageDraw  # Pillow is needed only to redraw the icon

    icon = source["icon"]
    size, scale = icon["size"], icon["supersample"]
    canvas = size * scale
    points = path_points(icon["path"])
    half = icon["stroke_width"] / 2
    xs, ys = [x for x, _ in points], [y for _, y in points]
    left, right, top, bottom = min(xs) - half, max(xs) + half, min(ys) - half, max(ys) + half
    unit = icon["mark_share"] * canvas / max(right - left, bottom - top)
    offset_x = canvas / 2 - unit * (left + right) / 2
    offset_y = canvas / 2 - unit * (top + bottom) / 2
    mapped = [(offset_x + unit * x, offset_y + unit * y) for x, y in points]
    image = Image.new("RGB", (canvas, canvas), icon["background"])
    draw = ImageDraw.Draw(image)
    radius = icon["stroke_width"] * unit / 2
    # Stamp a round brush along the densely sampled path: round joins and round caps, as in the mark,
    # without the seams that a thick polyline of many short segments leaves.
    for x, y in mapped:
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=icon["stroke"])
    target = directory / OUTPUT_DIR / icon["file"]
    image.resize((size, size), Image.LANCZOS).save(target, format="PNG", optimize=True)
    return target


# ---- command line -------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail when generated files are stale")
    parser.add_argument("--render-icon", action="store_true", help="redraw icon.png from the icon block (Pillow)")
    parser.add_argument("--spec-from", type=Path, help="saved OpenAPI document of the service to record")
    parser.add_argument("--shapes-from", type=Path, help="folder of saved responses named <operationId>.json")
    parser.add_argument("--connector", help="connector id for --spec-from and --shapes-from")
    parser.add_argument("--read-at", default=datetime.date.today().isoformat(), help="date the inputs were read")
    args = parser.parse_args(argv)
    directories = connector_dirs()
    if args.spec_from or args.shapes_from or args.render_icon:
        chosen = [d for d in directories if args.connector in (None, d.name)]
        if len(chosen) != 1:
            parser.error("name one connector with --connector")
        directory = chosen[0]
        source = load(directory)
        if args.spec_from:
            spec = json.loads(args.spec_from.read_text(encoding="utf-8"))
            url = source["connector"]["openapi_url"]
            (directory / SPEC_FACTS).write_bytes(encode(spec_facts(spec, url, args.read_at)))
            print(f"wrote {(directory / SPEC_FACTS).relative_to(ROOT)}")
        if args.shapes_from:
            shapes = live_shapes(source, args.shapes_from, args.read_at)
            (directory / LIVE_SHAPES).write_bytes(encode(shapes))
            print(f"wrote {(directory / LIVE_SHAPES).relative_to(ROOT)}")
        if args.render_icon:
            print(f"wrote {render_icon(directory, source).relative_to(ROOT)}")
    outputs: dict[Path, bytes] = {}
    for directory in directories:
        outputs.update(build(directory, load(directory)))
    stale = [path for path, data in outputs.items() if not path.exists() or path.read_bytes() != data]
    if args.check:
        for path in stale:
            print(f"stale: {path.relative_to(ROOT)}", file=sys.stderr)
        return 1 if stale else 0
    for path in stale:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(outputs[path])
        print(f"wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
