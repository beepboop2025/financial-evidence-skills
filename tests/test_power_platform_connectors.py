"""Offline certification checks for the Power Platform custom connectors.

The rules come from Microsoft Learn, read on 29 Nov 2026 (STEPS.md cites each page):
"Prepare Copilot Studio and Power Platform connector files for certification" (title, description, icon,
summary, description and response rules), "Fix Swagger Validator errors" (structural validator rules),
"Fix certification policy errors" (policy 5000.x), "Connector string guidance" (casing, 80 characters, no
trailing punctuation) and the custom connector FAQ (OpenAPI 2.0 only, files under 1 MB, schema limits). Rules that need Microsoft's services (title uniqueness, Solution Checker, the package validator,
runtime test calls) are listed in STEPS.md instead.
"""
import importlib.util
import json
import re
import struct
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("power_platform_connectors",
                                              ROOT / "scripts/build_power_platform_connectors.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)
DIRECTORIES = builder.connector_dirs()

# ---- Microsoft's documented limits ---------------------------------------------------------------------
TITLE_MAX = 30
DESCRIPTION_RANGE = (30, 500)          # "longer than 30 characters and shorter than 500 characters"
SUMMARY_MAX = 80                       # operation summaries and x-ms-summary
SUMMARY_CHARS = re.compile(r"^[A-Za-z0-9 ()]+$")   # "only alphanumeric characters or parentheses"
ICON_RANGE = (100, 230)
ICON_MAX_BYTES = 1024 * 1024           # policy 5000.2.1.2
LOGO_SHARE_MAX = 0.70                  # policy 5000.2.1.6
FORBIDDEN_BRAND = {"#ffffff", "#007ee5"}
SWAGGER_MAX_BYTES = 1024 * 1024        # FAQ: an OpenAPI definition must be less than 1 MB
SCHEMAS_PER_BODY_MAX = 512             # FAQ: maximum schema count per body
OPERATIONS_MAX = 256
SCHEMA_DEPTH_MAX = 8                   # SchemaTooDeep: kept well inside any service limit
RESERVED = re.compile(r"\b(API|Connector|Copilot Studio|Copilot|Power Apps|Power Automate|Power Platform|"
                      r"Power BI|Power Pages|Power Virtual Agents|Logic Apps|Dataverse|Power Fx|AI Builder)\b",
                      re.I)
TEMPLATE_HEADINGS = ["## Publisher: ", "## Prerequisites", "## Supported Operations", "## Obtaining Credentials",
                     "## Getting Started", "## Known Issues and Limitations", "## Frequently Asked Questions",
                     "## Deployment Instructions"]
CONNECTOR_FILES = {"apiDefinition.swagger.json", "apiProperties.json", "icon.png", "intro.md", "readme.md"}
SOURCE_FILES = {"connector.json", "live-shapes.json", "service-openapi-facts.json", "STEPS.md", "connector"}
# Categories seen on published connectors and in Microsoft's category list; Partner Center takes up to three.
CATEGORIES = {"AI", "Business Intelligence", "Business Management", "Collaboration", "Commerce", "Communication",
              "Content and Files", "Data", "Finance", "Human Resources", "Internet of Things", "IT Operations",
              "Lifestyle and Entertainment", "Marketing", "Productivity", "Sales and CRM", "Security",
              "Social Media", "Website"}

# ---- Swagger 2.0 vocabulary (OpenAPI 2.0 plus the connector extensions Microsoft's schema allows) ---------
TOP_KEYS = {"swagger", "info", "host", "basePath", "schemes", "consumes", "produces", "paths", "definitions",
            "parameters", "responses", "security", "securityDefinitions", "tags", "externalDocs",
            "x-ms-capabilities", "x-ms-connector-metadata", "x-ms-docs"}
INFO_KEYS = {"title", "version", "description", "termsOfService", "contact", "license"}
OPERATION_KEYS = {"tags", "summary", "description", "externalDocs", "operationId", "produces", "consumes",
                  "parameters", "responses", "schemes", "deprecated", "security", "x-ms-visibility",
                  "x-ms-api-annotation", "x-ms-capabilities", "x-ms-no-generic-test", "x-ms-safe-operation",
                  "x-ms-name-for-model", "x-ms-description-for-model"}
PARAMETER_KEYS = {"name", "in", "description", "required", "type", "format", "items", "collectionFormat",
                  "default", "maximum", "exclusiveMaximum", "minimum", "exclusiveMinimum", "maxLength",
                  "minLength", "pattern", "maxItems", "minItems", "enum", "multipleOf", "allowEmptyValue",
                  "x-ms-summary", "x-ms-visibility", "x-ms-dynamic-values", "x-ms-dynamic-list",
                  "x-ms-url-encoding", "x-ms-enum-values", "x-ms-test-value"}
SCHEMA_KEYS = {"type", "format", "title", "description", "default", "multipleOf", "maximum", "exclusiveMaximum",
               "minimum", "exclusiveMinimum", "maxLength", "minLength", "pattern", "maxItems", "minItems",
               "maxProperties", "minProperties", "required", "enum", "additionalProperties", "items",
               "properties", "readOnly", "example", "x-ms-summary", "x-ms-visibility", "x-nullable"}
# JSON Schema and OpenAPI 3 keywords that a 2.0 connector definition must not carry, plus uniqueItems,
# which Microsoft's validator names as unsupported (SwaggerKeywordNotSupported).
UNSUPPORTED = {"const", "oneOf", "anyOf", "not", "nullable", "examples", "if", "then", "else", "prefixItems",
               "contains", "propertyNames", "patternProperties", "dependentRequired", "dependentSchemas",
               "unevaluatedProperties", "unevaluatedItems", "$schema", "$id", "$defs", "contentMediaType",
               "contentEncoding", "deprecated", "writeOnly", "uniqueItems", "allOf", "discriminator"}
TYPES = {"object", "array", "string", "integer", "number", "boolean"}
FORMATS = {"int32", "int64", "float", "double", "byte", "binary", "date", "date-time", "password", "uri", "email"}

# ---- scanner hygiene for the Copilot Studio tool surface (the fleet MCP rules, 23 Nov 2026) -------------
URL = re.compile(r"https?://|www\.|\b[a-z0-9-]+\.(?:in|info|com|org|net|io)\b", re.I)
SENSITIVE = re.compile(
    r"pass(?:word|words|wd)|credential|credit[ -]?card|card number|\bcvv\b|\bssn\b|social security|\bpii\b"
    r"|personal data|\bsecrets?\b|api[ _-]?keys?\b|private key|seed phrase|webhook|callback url|\bfeedback\b",
    re.I)
IMPERATIVE = re.compile(
    r"ignore (?:all |any )?(?:previous|prior)|disregard|before (?:you )?answer|instead of answering|you must"
    r"|always (?:call|use)|do not tell|\bIMPORTANT\b|use (?:these|this) (?:tools?|operations?) first|if the user",
    re.I)
EMOJI = re.compile("[" + chr(0x1F000) + "-" + chr(0x1FAFF) + chr(0x2600) + "-" + chr(0x27BF) + "]")
SECRET_PARAM = re.compile(r"^(pass(word)?|passwd|secret|api[_-]?key|apikey|token|auth|bearer|private[_-]?key)$",
                          re.I)
LEGACY_ROUTE = re.compile(r"gauge|tide|/asof/|/api/public$|stress", re.I)
SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "per", "the", "to"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def operations(swagger):
    for path, item in swagger["paths"].items():
        for method, op in item.items():
            yield path, method, op


def schema_nodes(schema, where="$", depth=0):
    """Every schema node with its path; array items are written as name[]."""
    yield where, schema, depth
    for name, inner in (schema.get("properties") or {}).items():
        yield from schema_nodes(inner, f"{where}.{name}", depth + 1)
    if isinstance(schema.get("items"), dict):
        yield from schema_nodes(schema["items"], f"{where}[]", depth + 1)


def property_nodes(schema, where="$"):
    """Named properties only (not array item schemas), the entries a flow designer lists."""
    for name, inner in (schema.get("properties") or {}).items():
        yield f"{where}.{name}", inner
        yield from property_nodes(inner, f"{where}.{name}")
    items = schema.get("items")
    if isinstance(items, dict):
        yield from property_nodes(items, f"{where}[]")


def title_case(text):
    words = text.split()
    return all(word[0].isupper() or word[0].isdigit() or word[0] == "(" or word in SMALL_WORDS
               for word in words) and words[0][0].isupper()


def png_pixels(data):
    """Decode an 8-bit, non-interlaced RGB or RGBA PNG with the standard library."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG file")
    pos, idat, header, chunks = 8, b"", None, []
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        chunks.append(kind)
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
    width, height, depth, color, _, _, interlace = header
    if depth != 8 or interlace or color not in (2, 6):
        raise ValueError(f"unsupported PNG layout depth={depth} color={color} interlace={interlace}")
    channels = 3 if color == 2 else 4
    raw, stride, rows, previous, offset = zlib.decompress(idat), width * channels, [], bytearray(width * channels), 0
    for _ in range(height):
        kind, line = raw[offset], bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        for x in range(stride):
            left = line[x - channels] if x >= channels else 0
            up = previous[x]
            corner = previous[x - channels] if x >= channels else 0
            if kind == 1:
                line[x] = (line[x] + left) & 255
            elif kind == 2:
                line[x] = (line[x] + up) & 255
            elif kind == 3:
                line[x] = (line[x] + ((left + up) >> 1)) & 255
            elif kind == 4:
                estimate = left + up - corner
                pa, pb, pc = abs(estimate - left), abs(estimate - up), abs(estimate - corner)
                line[x] = (line[x] + (left if pa <= pb and pa <= pc else up if pb <= pc else corner)) & 255
        rows.append(line)
        previous = line
    pixels = [[tuple(row[x * channels:(x + 1) * channels]) for x in range(width)] for row in rows]
    return {"width": width, "height": height, "color": color, "chunks": chunks, "pixels": pixels}


def hex_rgb(value):
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))


def shape_types(node):
    return set((node if isinstance(node, str) else node["types"]).split("|"))


def live_node(live, path):
    """Follow a declared path such as a.b[].c through a live shape; None when the sample lacks it."""
    node = live
    for part in re.findall(r"\[\]|[^.\[\]]+", path):
        if isinstance(node, str):
            return None
        node = node.get("items") if part == "[]" else node.get("properties", {}).get(part)
        if node is None:
            return None
    return node


def shape_problems(schema, live, where, unsampled):
    """Compare a declared response schema with a value-free live shape; return what does not match."""
    problems = []
    declared = schema.get("type")
    if declared is None:          # an untyped item (such as one member of a date and value pair) takes any type
        return problems
    allowed = {declared} | ({"integer"} if declared == "number" else set())
    if schema.get("x-nullable"):
        allowed.add("null")
    extra = shape_types(live) - allowed
    if extra:
        problems.append(f"{where}: declared {declared}, live also {sorted(extra)}")
    live_props = {} if isinstance(live, str) else live.get("properties", {})
    for name, inner in (schema.get("properties") or {}).items():
        path = f"{where}.{name}" if where else name
        if name in live_props:
            problems += shape_problems(inner, live_props[name], path, unsampled)
        elif path not in unsampled:
            problems.append(f"{path}: declared but absent from the live sample")
    items = schema.get("items")
    if isinstance(items, dict) and "type" in items:
        live_items = None if isinstance(live, str) else live.get("items")
        if live_items is not None:
            problems += shape_problems(items, live_items, f"{where}[]", unsampled)
        elif f"{where}[]" not in unsampled:
            problems.append(f"{where}[]: the live array was empty, so its items are unconfirmed")
    return problems


class ConnectorFixture:
    def __init__(self, directory):
        self.directory = directory
        self.out = directory / builder.OUTPUT_DIR
        self.source = builder.load(directory)
        self.swagger = read_json(self.out / "apiDefinition.swagger.json")
        self.properties = read_json(self.out / "apiProperties.json")
        self.intro = (self.out / "intro.md").read_text(encoding="utf-8")
        self.shapes = read_json(directory / builder.LIVE_SHAPES)
        self.facts = read_json(directory / builder.SPEC_FACTS)

    def visible_texts(self):
        info = self.swagger["info"]
        yield "info.title", info["title"]
        yield "info.description", info["description"]
        for path, method, op in operations(self.swagger):
            yield f"{op['operationId']}.summary", op["summary"]
            yield f"{op['operationId']}.description", op["description"]
            for parameter in op["parameters"]:
                yield f"{op['operationId']}.{parameter['name']}.x-ms-summary", parameter["x-ms-summary"]
                yield f"{op['operationId']}.{parameter['name']}.description", parameter["description"]
                for entry in parameter.get("x-ms-enum-values", []):
                    yield f"{op['operationId']}.{parameter['name']}.enum", entry["displayName"]
            for code, response in op["responses"].items():
                yield f"{op['operationId']}.{code}", response["description"]
                for where, node in property_nodes(response.get("schema", {})):
                    for key in ("x-ms-summary", "description"):
                        if key in node:
                            yield f"{op['operationId']}{where}.{key}", node[key]


FIXTURES = [ConnectorFixture(directory) for directory in DIRECTORIES]


class GeneratedFilesTests(unittest.TestCase):
    def test_there_is_a_seiche_connector_and_no_other(self):
        # The LiquiLens connectors are another session's work; this generator builds only what is here.
        self.assertEqual([directory.name for directory in DIRECTORIES], ["seiche"])

    def test_generated_files_are_current(self):
        self.assertEqual(builder.main(["--check"]), 0)

    def test_file_names_match_the_packaging_guide(self):
        for fixture in FIXTURES:
            self.assertEqual({path.name for path in fixture.out.iterdir()}, CONNECTOR_FILES)
            self.assertEqual({path.name for path in fixture.directory.iterdir()}, SOURCE_FILES)

    def test_every_new_file_is_ascii_without_dashes(self):
        paths = [ROOT / "scripts/build_power_platform_connectors.py", Path(__file__)]
        for fixture in FIXTURES:
            paths += [path for path in fixture.directory.rglob("*") if path.is_file() and path.suffix != ".png"]
        dashes = {chr(0x2013), chr(0x2014)}
        for path in paths:
            data = path.read_bytes()
            self.assertFalse([b for b in data if b > 127], f"non-ASCII byte in {path.name}")
            text = data.decode("ascii")
            if path.suffix == ".json":
                text = json.dumps(json.loads(text), ensure_ascii=False)  # catches escaped dashes too
            self.assertFalse(dashes & set(text), f"en or em dash in {path.name}")

    def test_lint_catches_what_it_should(self):
        for bad in ("It predicts funding stress", "An early warning signal", "The best rates",
                    "A leading source", "Our partner bank", "A certified feed", "Endorsed by a central bank",
                    "Rates " + chr(0x2014) + " dated", "No" + chr(0x200B) + "te", "We guarantee freshness"):
            self.assertNotEqual(builder.lint(bad), [], bad)
        self.assertEqual(builder.lint("Seiche is free and stays free. Percentiles are not a forecast."), [])


class SwaggerStructureTests(unittest.TestCase):
    def test_openapi_2_0_document_shape(self):
        for fixture in FIXTURES:
            doc, connector = fixture.swagger, fixture.source["connector"]
            self.assertEqual(doc["swagger"], "2.0")
            self.assertLessEqual(set(doc), TOP_KEYS)
            self.assertLessEqual(set(doc["info"]), INFO_KEYS)
            self.assertEqual(doc["host"], connector["host"])
            self.assertRegex(doc["host"], r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")  # HostNameNotValid: no scheme or path
            self.assertTrue(doc["basePath"].startswith("/"))                 # BasePathNotValid
            self.assertEqual(doc["schemes"], ["https"])                      # policy 5000.3.1.6: HTTPS only
            self.assertEqual(doc["produces"], ["application/json"])
            self.assertEqual(doc["consumes"], ["application/json"])
            self.assertRegex(doc["info"]["version"], r"^\d+\.\d+\.\d+$")
            self.assertRegex(doc["info"]["contact"]["email"], r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[a-z]{2,}$")
            self.assertTrue(doc["info"]["contact"]["url"].startswith("https://"))
            self.assertLess((fixture.out / "apiDefinition.swagger.json").stat().st_size, SWAGGER_MAX_BYTES)

    def test_anonymous_connection(self):
        # A no-auth connector carries no security scheme and no connection parameters.
        for fixture in FIXTURES:
            self.assertEqual(fixture.swagger["securityDefinitions"], {})
            self.assertEqual(fixture.swagger["security"], [])
            self.assertEqual(fixture.properties["properties"]["connectionParameters"], {})

    def test_connector_metadata(self):
        for fixture in FIXTURES:
            entries = {e["propertyName"]: e["propertyValue"] for e in fixture.swagger["x-ms-connector-metadata"]}
            self.assertEqual(set(entries), {"Website", "Privacy policy", "Categories"})
            self.assertTrue(entries["Website"].startswith("https://"))
            self.assertTrue(entries["Privacy policy"].startswith("https://"))
            categories = entries["Categories"].split(";")
            self.assertLessEqual(len(categories), 3)
            self.assertLessEqual(set(categories), CATEGORIES)

    def test_paths_and_operation_ids(self):
        for fixture in FIXTURES:
            ids, lowered = [], set()
            for path, method, op in operations(fixture.swagger):
                self.assertEqual(method, "get")
                self.assertTrue(path.startswith("/"))                           # OperationPathMustStartWithSlash
                self.assertNotRegex(path, r"[?#*]")                              # no query, fragment or wildcard
                self.assertNotIn(path.lower(), lowered)                          # PathRedefined
                lowered.add(path.lower())
                self.assertLessEqual(set(op), OPERATION_KEYS)
                self.assertRegex(op["operationId"], r"^[A-Z][a-z]+(?:[A-Z][a-z0-9]*)+$")  # PascalCase
                self.assertLessEqual(len(op["operationId"]), 64)
                ids.append(op["operationId"])
                self.assertIn(op["x-ms-visibility"], {"important", "advanced"})  # never hidden
            self.assertEqual(len(ids), len(set(ids)))                            # OperationIdNotUnique
            self.assertLessEqual(len(ids), OPERATIONS_MAX)
            self.assertTrue(8 <= len(ids) <= 12)

    def test_parameters(self):
        for fixture in FIXTURES:
            for path, method, op in operations(fixture.swagger):
                template = set(re.findall(r"\{([^}]+)\}", path))
                declared = set()
                for parameter in op["parameters"]:
                    where = f"{op['operationId']}.{parameter['name']}"
                    self.assertLessEqual(set(parameter), PARAMETER_KEYS, where)
                    self.assertIn(parameter["in"], {"path", "query"}, where)   # no body or form data on GET
                    self.assertNotEqual(parameter["name"].lower(), "connectionid")
                    self.assertNotRegex(parameter["name"], SECRET_PARAM)
                    self.assertIn(parameter["type"], {"string", "integer", "number", "boolean"}, where)
                    self.assertIn(parameter["x-ms-visibility"], {"important", "advanced"}, where)
                    declared.add(parameter["name"])
                    if parameter["in"] == "path":
                        self.assertTrue(parameter["required"], where)          # PathParameterMustBeRequired
                        self.assertEqual(parameter["x-ms-url-encoding"], "single", where)
                    else:
                        self.assertNotIn("x-ms-url-encoding", parameter, where)  # QueryParameterEncodingNotSupported
                    if parameter["type"] == "string":                            # every free-text input is bounded
                        self.assertTrue({"enum", "pattern", "maxLength"} & set(parameter), where)
                    if "pattern" in parameter:
                        re.compile(parameter["pattern"])
                    if "minimum" in parameter and "maximum" in parameter:
                        self.assertLessEqual(parameter["minimum"], parameter["maximum"], where)
                    if "minLength" in parameter and "maxLength" in parameter:
                        self.assertLessEqual(parameter["minLength"], parameter["maxLength"], where)
                    if "default" in parameter:
                        kind = {"string": str, "integer": int, "number": (int, float), "boolean": bool}
                        self.assertIsInstance(parameter["default"], kind[parameter["type"]], where)
                        if "enum" in parameter:
                            self.assertIn(parameter["default"], parameter["enum"], where)
                        if "minimum" in parameter:
                            self.assertGreaterEqual(parameter["default"], parameter["minimum"], where)
                        if "maximum" in parameter:
                            self.assertLessEqual(parameter["default"], parameter["maximum"], where)
                    if "enum" in parameter:
                        self.assertTrue(parameter["enum"], where)
                        self.assertEqual(len(parameter["enum"]), len(set(parameter["enum"])), where)
                        names = parameter.get("x-ms-enum-values", [])
                        self.assertEqual([entry["value"] for entry in names], parameter["enum"], where)
                        self.assertTrue(all(entry["displayName"] for entry in names), where)
                self.assertEqual(template, {p["name"] for p in op["parameters"] if p["in"] == "path"},
                                 op["operationId"])
                self.assertEqual(len(declared), len(op["parameters"]), op["operationId"])

    def test_dynamic_values_point_at_a_list_operation(self):
        for fixture in FIXTURES:
            by_id = {op["operationId"]: op for _, _, op in operations(fixture.swagger)}
            for _, _, op in operations(fixture.swagger):
                for parameter in op["parameters"]:
                    dynamic = parameter.get("x-ms-dynamic-values")
                    if not dynamic:
                        continue
                    target = by_id[dynamic["operationId"]]              # OperationIdNotFound
                    self.assertEqual(dynamic["parameters"], {})
                    self.assertFalse([p for p in target["parameters"] if p.get("required")])
                    collection = target["responses"]["200"]["schema"]["properties"][dynamic["value-collection"]]
                    self.assertEqual(collection["type"], "array")         # InvokedOperationShouldProduceArray
                    item = collection["items"]["properties"]
                    self.assertIn(dynamic["value-path"], item)            # InvokedOperationShouldProduceProperty
                    self.assertIn(dynamic["value-title"], item)

    def test_responses_have_exact_schemas(self):
        for fixture in FIXTURES:
            for path, method, op in operations(fixture.swagger):
                responses, where = op["responses"], op["operationId"]
                self.assertIn("200", responses, where)                    # SchemaDefinitionSetIncorrectly
                for code in responses:
                    self.assertRegex(code, r"^[1-5]\d\d$", where)          # ResponseMustBeDefaultOrHttpStatusCode
                with_schema = [code for code, response in responses.items() if "schema" in response]
                self.assertEqual(with_schema, ["200"], where)             # one schema; none on default
                schema = responses["200"]["schema"]
                self.assertEqual(schema["type"], "object", where)
                self.assertTrue(schema["properties"], where)              # policy 5000.2.4.4: no empty schema
                nodes = list(schema_nodes(schema))
                self.assertLessEqual(len(nodes), SCHEMAS_PER_BODY_MAX, where)
                self.assertLessEqual(max(depth for _, _, depth in nodes), SCHEMA_DEPTH_MAX, where)
                for node_path, node, _ in nodes:
                    label = f"{where}{node_path}"
                    self.assertTrue(node, label)                           # policy 5000.2.4.6: no empty property
                    self.assertFalse(UNSUPPORTED & set(node), label)
                    self.assertLessEqual(set(node), SCHEMA_KEYS, label)
                    if "type" in node:
                        self.assertIn(node["type"], TYPES, label)          # one type, never a type list
                    if "format" in node:
                        self.assertIn(node["format"], FORMATS, label)
                    if node.get("type") == "array":
                        self.assertIsInstance(node.get("items"), dict, label)   # ArrayHasNoItems
                    if "required" in node:
                        self.assertTrue(node["required"], label)                 # RequiredPropertyArrayEmpty
                        self.assertLessEqual(set(node["required"]), set(node.get("properties", {})), label)
                    if node.get("x-nullable") is not None:
                        self.assertIs(node["x-nullable"], True, label)


class StringRuleTests(unittest.TestCase):
    def test_title_and_description(self):
        for fixture in FIXTURES:
            title, description = fixture.swagger["info"]["title"], fixture.swagger["info"]["description"]
            self.assertLessEqual(len(title), TITLE_MAX)
            self.assertRegex(title, r"^[A-Za-z0-9][A-Za-z0-9 ]*[A-Za-z0-9]$")   # ends alphanumeric
            self.assertNotRegex(title, RESERVED)
            self.assertGreater(len(description), DESCRIPTION_RANGE[0])
            self.assertLess(len(description), DESCRIPTION_RANGE[1])
            self.assertNotRegex(description, RESERVED)
            self.assertNotRegex(description, URL)                     # policy 5000.2.3.6
            self.assertNotEqual(title, description)

    def test_operation_summaries_and_descriptions(self):
        for fixture in FIXTURES:
            summaries = []
            for path, method, op in operations(fixture.swagger):
                summary, description, where = op["summary"], op["description"], op["operationId"]
                self.assertLessEqual(len(summary), SUMMARY_MAX, where)
                self.assertRegex(summary, SUMMARY_CHARS, where)        # no slash, no punctuation
                self.assertRegex(summary, r"[A-Za-z0-9]$", where)      # no trailing period or space
                self.assertTrue(summary[0].isupper(), where)           # sentence case
                self.assertNotRegex(summary, RESERVED, where)
                self.assertRegex(description, r"[.!?]$", where)        # full sentences end with punctuation
                self.assertNotRegex(description, RESERVED, where)
                self.assertNotEqual(summary.rstrip("."), description.rstrip("."), where)
                self.assertLess(len(description), 1000, where)
                summaries.append(summary)
            self.assertEqual(len(summaries), len(set(summaries)))

    def test_parameter_strings(self):
        for fixture in FIXTURES:
            for _, _, op in operations(fixture.swagger):
                for parameter in op["parameters"]:
                    where = f"{op['operationId']}.{parameter['name']}"
                    summary, description = parameter["x-ms-summary"], parameter["description"]
                    self.assertLessEqual(len(summary), SUMMARY_MAX, where)
                    self.assertRegex(summary, SUMMARY_CHARS, where)
                    self.assertTrue(title_case(summary), where)
                    self.assertNotRegex(summary, RESERVED, where)
                    self.assertRegex(description, r"[.!?]$", where)
                    self.assertNotEqual(summary, description, where)
                    self.assertNotRegex(description, RESERVED, where)

    def test_response_property_strings(self):
        for fixture in FIXTURES:
            for _, _, op in operations(fixture.swagger):
                for where, node in property_nodes(op["responses"]["200"]["schema"]):
                    label = f"{op['operationId']}{where}"
                    self.assertIn("x-ms-summary", node, label)
                    self.assertIn("description", node, label)
                    self.assertLessEqual(len(node["x-ms-summary"]), SUMMARY_MAX, label)
                    self.assertRegex(node["x-ms-summary"], SUMMARY_CHARS, label)
                    self.assertTrue(title_case(node["x-ms-summary"]), label)
                    self.assertRegex(node["description"], r"[.!?]$", label)
                    self.assertNotEqual(node["x-ms-summary"], node["description"], label)

    def test_titles_are_unique_among_siblings(self):
        # The designer lists inputs and outputs by x-ms-summary; two siblings with one title look identical.
        for fixture in FIXTURES:
            for _, _, op in operations(fixture.swagger):
                titles = [parameter["x-ms-summary"] for parameter in op["parameters"]]
                self.assertEqual(len(titles), len(set(titles)), op["operationId"])
                for where, node, _ in schema_nodes(op["responses"]["200"]["schema"]):
                    names = [inner["x-ms-summary"] for inner in (node.get("properties") or {}).values()]
                    self.assertEqual(len(names), len(set(names)), f"{op['operationId']}{where}")

    def test_visible_text_passes_the_lab_claim_rules(self):
        for fixture in FIXTURES:
            for where, text in fixture.visible_texts():
                self.assertEqual(builder.lint(text), [], f"{where}: {text[:100]}")
                self.assertNotRegex(text, EMOJI, where)
            self.assertEqual(builder.lint(fixture.intro), [])

    def test_tool_metadata_hygiene(self):
        # In Copilot Studio each operation becomes an agent tool; scanners grade its advertised text.
        for fixture in FIXTURES:
            ids = [op["operationId"] for _, _, op in operations(fixture.swagger)]
            for where, text in fixture.visible_texts():
                if where in ("info.title",):
                    continue
                self.assertNotRegex(text, URL, where)
                self.assertNotRegex(text, SENSITIVE, where)
                self.assertNotRegex(text, IMPERATIVE, where)
                self.assertNotRegex(text, RESERVED, where)       # no product names anywhere in the definition
                self.assertFalse([i for i in ids if i in text], f"{where} names an operation id")

    def test_required_research_boundaries_are_stated(self):
        for fixture in FIXTURES:
            description = fixture.swagger["info"]["description"]
            for phrase in ("free", "not investment advice", "executes nothing", "reads no private records",
                           "never zero, calm or healthy"):
                self.assertIn(phrase, description)
            for phrase in ("free and stays free", "not investment advice", "executes nothing",
                           "reads no private records",
                           "Legacy forecasts, stress scores, backtests and replays are unavailable pending source "
                           "qualification", "reference rates, not executable quotes", "never zero, calm or healthy"):
                self.assertIn(phrase, fixture.intro)
            texts = " ".join(text for _, text in fixture.visible_texts())
            self.assertIn("reference rates, not executable quotes", texts)
            self.assertNotRegex(texts + fixture.intro,
                                r"(forecasts?|stress scores?|backtests?|replays?) (is|are) available")


class DocumentationTests(unittest.TestCase):
    def test_intro_and_readme_follow_the_template(self):
        for fixture in FIXTURES:
            readme = (fixture.out / "readme.md").read_text(encoding="utf-8")
            self.assertEqual(readme, fixture.intro)
            lines = fixture.intro.splitlines()
            self.assertEqual(lines[0], "# " + fixture.swagger["info"]["title"])
            positions = []
            for heading in TEMPLATE_HEADINGS:
                matches = [n for n, line in enumerate(lines) if line.startswith(heading)]
                self.assertEqual(len(matches), 1, heading)
                positions.append(matches[0])
            self.assertEqual(positions, sorted(positions))
            self.assertIn("## Publisher: " + fixture.properties["properties"]["publisher"], lines)
            first = lines[2]
            self.assertTrue(2 <= len(re.findall(r"[.!?](?:\s|$)", first)) <= 3, first)
            start, end = positions[2], positions[3]
            operations_section = lines[start:end]
            for _, _, op in operations(fixture.swagger):
                self.assertIn("### " + op["summary"], operations_section)

    def test_steps_cite_microsoft_and_stay_in_bounds(self):
        for fixture in FIXTURES:
            steps = (fixture.directory / "STEPS.md").read_text(encoding="utf-8")
            for page in ("submit-certification", "certification-submission", "submit-for-certification",
                         "certification-swagger-validator-rules", "certification-policy-errors",
                         "connector-string-guidance", "github.com/microsoft/PowerPlatformConnectors"):
                self.assertIn(page, steps)
            self.assertIn("29 Nov 2026", steps)
            self.assertIn("separate owner session", steps)
            # STEPS.md describes Microsoft's certification process and its Partner Center portal; with those
            # names set aside, every other claim rule applies.
            process = re.sub(r"Partner Center|\b(certified|certification|certify)\b", "", steps, flags=re.I)
            self.assertEqual(builder.lint(process), [])


class ApiPropertiesTests(unittest.TestCase):
    def test_properties_file(self):
        for fixture in FIXTURES:
            doc, connector = fixture.properties, fixture.source["connector"]
            self.assertEqual(set(doc), {"properties"})
            props = doc["properties"]
            self.assertLessEqual(set(props), {"iconBrandColor", "publisher", "stackOwner", "capabilities",
                                              "connectionParameters", "policyTemplateInstances"})
            self.assertNotIn("policyTemplateInstances", props)   # no policy is needed for a direct read
            self.assertEqual(props["publisher"], "LIQUILENS PRIVATE LIMITED")
            self.assertEqual(props["stackOwner"], "LIQUILENS PRIVATE LIMITED")
            self.assertLessEqual(set(props["capabilities"]), {"actions", "triggers"})
            self.assertRegex(props["iconBrandColor"], r"^#[0-9a-fA-F]{6}$")
            self.assertNotIn(props["iconBrandColor"].lower(), FORBIDDEN_BRAND)  # policy 5000.2.1.1
            self.assertEqual(props["iconBrandColor"], connector["icon_brand_color"])


class IconTests(unittest.TestCase):
    def test_icon_meets_the_verified_publisher_rules(self):
        for fixture in FIXTURES:
            path = fixture.out / "icon.png"
            data = path.read_bytes()
            self.assertLess(len(data), ICON_MAX_BYTES)
            image = png_pixels(data)
            width, height, pixels = image["width"], image["height"], image["pixels"]
            self.assertEqual(width, height)                                         # 1:1
            self.assertTrue(ICON_RANGE[0] <= width <= ICON_RANGE[1])
            self.assertEqual(width, fixture.source["icon"]["size"])
            self.assertNotIn(b"tRNS", image["chunks"])
            if image["color"] == 6:
                self.assertTrue(all(p[3] == 255 for row in pixels for p in row))     # non-transparent
            brand = hex_rgb(fixture.properties["properties"]["iconBrandColor"])
            self.assertEqual(hex_rgb(fixture.source["icon"]["background"]), brand)
            border = pixels[0] + pixels[-1] + [row[0] for row in pixels] + [row[-1] for row in pixels]
            self.assertEqual({p[:3] for p in border}, {brand})                       # square, consistent, brand
            self.assertNotEqual(brand, (255, 255, 255))
            mark = [(x, y) for y, row in enumerate(pixels) for x, p in enumerate(row)
                    if max(abs(a - b) for a, b in zip(p[:3], brand)) > 6]
            self.assertTrue(mark, "the icon shows no mark")
            mark_width = max(x for x, _ in mark) - min(x for x, _ in mark) + 1
            mark_height = max(y for _, y in mark) - min(y for _, y in mark) + 1
            self.assertLess(mark_width, LOGO_SHARE_MAX * width)                      # policy 5000.2.1.6
            self.assertLess(mark_height, LOGO_SHARE_MAX * height)
            stroke = hex_rgb(fixture.source["icon"]["stroke"])
            self.assertIn(stroke, {p[:3] for row in pixels for p in row})            # the mark's own blue


class ServiceEvidenceTests(unittest.TestCase):
    def test_operations_exist_in_the_service_openapi_document(self):
        for fixture in FIXTURES:
            facts = fixture.facts
            self.assertEqual(facts["source"], fixture.source["connector"]["openapi_url"])
            self.assertTrue(facts["service_version"])
            for path, method, op in operations(fixture.swagger):
                where = op["operationId"]
                self.assertIn(path, facts["paths"], where)
                spec_op = facts["paths"][path][method]
                self.assertFalse(spec_op["unavailable"], where)          # never a route under rights review
                self.assertFalse(path.startswith(("/undertow/", "/api/trade-safety/")), where)
                self.assertNotRegex(path, LEGACY_ROUTE, where)           # no legacy score, tide or replay route
                self.assertIn("200", spec_op["responses"], where)
                spec_params = {(p["name"], p["in"]): p for p in spec_op["parameters"]}
                for parameter in op["parameters"]:
                    key = (parameter["name"], parameter["in"])
                    self.assertIn(key, spec_params, f"{where}.{parameter['name']}")
                    expected = spec_params[key]
                    if "type" in expected:
                        self.assertEqual(parameter["type"], expected["type"], where)
                    if expected["required"]:
                        self.assertTrue(parameter["required"], where)
                    for bound in ("minimum", "minLength"):
                        if bound in expected:
                            self.assertIn(bound, parameter, where)
                            self.assertGreaterEqual(parameter[bound], expected[bound], where)
                    for bound in ("maximum", "maxLength"):
                        if bound in expected:
                            self.assertIn(bound, parameter, where)
                            self.assertLessEqual(parameter[bound], expected[bound], where)
                    if "pattern" in expected:
                        self.assertEqual(parameter["pattern"], expected["pattern"], where)
                    if "enum" in expected:
                        self.assertLessEqual(set(parameter["enum"]), set(expected["enum"]), where)
                    if not parameter["required"] and "default" in expected:
                        self.assertEqual(parameter.get("default"), expected["default"], where)
            used = {(path, method) for path, method, _ in operations(fixture.swagger)}
            for path, methods in facts["paths"].items():
                for method, spec_op in methods.items():
                    if spec_op["unavailable"] or method != "get":
                        self.assertNotIn((path, method), used, path)

    def test_declared_fields_match_the_live_shapes(self):
        for fixture in FIXTURES:
            shapes = fixture.shapes["operations"]
            self.assertEqual(fixture.shapes["host"], fixture.swagger["host"])
            for path, method, op in operations(fixture.swagger):
                where = op["operationId"]
                source_op = next(o for o in fixture.source["operations"] if o["operationId"] == where)
                self.assertIn(where, shapes)
                self.assertEqual(shapes[where]["request"], f"GET {source_op['sample']}")
                self.assertTrue(source_op["sample"].split("?")[0].startswith(path.split("{")[0]), where)
                unsampled = source_op.get("unsampled", {})
                self.assertTrue(all(reason.strip() for reason in unsampled.values()), where)
                live = shapes[where]["shape"]
                problems = shape_problems(op["responses"]["200"]["schema"], live, "", set(unsampled))
                self.assertEqual(problems, [], where)
                for name in unsampled:                       # an exception must still be needed
                    self.assertIsNone(live_node(live, name), f"{where}: {name} is in the live sample now")

    def test_live_shapes_carry_no_values(self):
        known = {"object", "array", "string", "integer", "number", "boolean", "null"}

        def walk(node):
            if isinstance(node, str):
                self.assertLessEqual(set(node.split("|")), known, node)
                return
            self.assertLessEqual(set(node), {"types", "properties", "items"})
            self.assertLessEqual(set(node["types"].split("|")), known)
            for inner in node.get("properties", {}).values():
                walk(inner)
            if "items" in node:
                walk(node["items"])

        for fixture in FIXTURES:
            for entry in fixture.shapes["operations"].values():
                walk(entry["shape"])


if __name__ == "__main__":
    unittest.main()
