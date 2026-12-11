"""Standard attachment adapters: the customer's own rows in, one row shape out.

Supported inputs are CSV (what Excel, Power BI and most OData clients export),
JSON and JSON Lines (webhook or stream payloads), a read-only SQLite query and,
when pyarrow is installed, Parquet. Every input is normalized by a declared
mapping into ``liquilens.attachment-row.v1`` rows. Nothing leaves the machine.

A blank measure is missing, never zero. A row that cannot be read goes to the
rejected list with a reason; it is never silently dropped.
"""

from __future__ import annotations

import csv
from datetime import date
import hashlib
import json
import math
from pathlib import Path
import sqlite3

SCHEMA = "liquilens.attachment-mapping.v1"
ROW_SCHEMA = "liquilens.attachment-row.v1"
IDENTIFIERS = ("canonical_id", "cin", "lei", "review_slug", "name")
MAX_ROWS = 500_000


def read_csv(path, *, delimiter=","):
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle, delimiter=delimiter))


def read_json(path):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("value"), list):
        raw = raw["value"]  # OData JSON response body
    if not isinstance(raw, list):
        raise ValueError("JSON input must be a list of objects or an OData body with a value list")
    return raw


def read_jsonl(path):
    with Path(path).open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def read_sqlite(path, query, params=()):
    """Run one read-only query against a local SQLite file (a warehouse extract, for example)."""
    if not isinstance(query, str) or not query.lstrip().lower().startswith(("select", "with")):
        raise ValueError("only a SELECT query is accepted")
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(query, params).fetchmany(MAX_ROWS + 1)]
    finally:
        connection.close()


def read_parquet(path):
    try:
        import pyarrow.parquet as parquet
    except ImportError as exc:  # optional dependency
        raise ValueError("Parquet input needs pyarrow; install it or export CSV instead") from exc
    return parquet.read_table(path).to_pylist()


def read_source(path, *, query=None):
    suffix = Path(path).suffix.lower()
    if suffix in (".csv", ".tsv"):
        return read_csv(path, delimiter="\t" if suffix == ".tsv" else ",")
    if suffix in (".jsonl", ".ndjson"):
        return read_jsonl(path)
    if suffix == ".json":
        return read_json(path)
    if suffix in (".sqlite", ".sqlite3", ".db"):
        if not query:
            raise ValueError("a SQLite source needs a SELECT query")
        return read_sqlite(path, query)
    if suffix == ".parquet":
        return read_parquet(path)
    raise ValueError(f"unsupported input type: {suffix or 'no extension'}")


def load_mapping(value):
    if isinstance(value, (str, Path)):
        value = json.loads(Path(value).read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("schema") != SCHEMA:
        raise ValueError(f"mapping must declare schema {SCHEMA}")
    unknown = set(value) - {"schema", "book", "row_id", "identifiers", "measures", "dimensions",
                            "book_as_of", "book_as_of_column", "units"}
    if unknown:
        raise ValueError(f"unknown mapping fields: {sorted(unknown)}")
    if not isinstance(value.get("book"), str) or not value["book"].strip():
        raise ValueError("mapping.book names the private book these rows belong to")
    if not isinstance(value.get("row_id"), str):
        raise ValueError("mapping.row_id names the column that identifies each row")
    identifiers = value.get("identifiers")
    if not isinstance(identifiers, dict) or not identifiers or set(identifiers) - set(IDENTIFIERS):
        raise ValueError(f"mapping.identifiers maps any of {IDENTIFIERS} to columns")
    for name in ("measures", "dimensions", "units"):
        if not isinstance(value.get(name, {}), dict):
            raise ValueError(f"mapping.{name} must be an object")
    if bool(value.get("book_as_of")) == bool(value.get("book_as_of_column")):
        raise ValueError("give exactly one of mapping.book_as_of or mapping.book_as_of_column")
    if value.get("book_as_of"):
        date.fromisoformat(value["book_as_of"])
    return value


def number(raw):
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, bool):
        raise ValueError("boolean is not a measure")
    if isinstance(raw, (int, float)):
        value = float(raw)
    else:
        text = str(raw).strip().replace(",", "").replace("_", "")
        negative = text.startswith("(") and text.endswith(")")
        value = float(text.strip("()"))
        value = -value if negative else value
    if not math.isfinite(value):
        raise ValueError("measure is not finite")
    return value


def normalize(rows, mapping):
    """Return (rows, rejected) in the attachment-row shape."""
    mapping = load_mapping(mapping)
    if len(rows) > MAX_ROWS:
        raise ValueError(f"input exceeds {MAX_ROWS} rows; split the book")
    accepted, rejected, seen = [], [], set()
    for index, raw in enumerate(rows, start=1):
        try:
            if not isinstance(raw, dict):
                raise ValueError("row is not an object")
            row_id = raw.get(mapping["row_id"])
            if row_id in (None, ""):
                raise ValueError(f"missing row id column {mapping['row_id']!r}")
            row_id = str(row_id).strip()
            if row_id in seen:
                raise ValueError(f"duplicate row id {row_id!r}")
            identifiers = {name: str(raw.get(column)).strip() for name, column in mapping["identifiers"].items()
                           if raw.get(column) not in (None, "")}
            if not identifiers:
                raise ValueError("row has no identifier values")
            measures = {name: number(raw.get(column)) for name, column in mapping.get("measures", {}).items()}
            dimensions = {name: (None if raw.get(column) in (None, "") else str(raw.get(column)).strip())
                          for name, column in mapping.get("dimensions", {}).items()}
            book_as_of = mapping.get("book_as_of") or raw.get(mapping["book_as_of_column"])
            book_as_of = date.fromisoformat(str(book_as_of).strip()[:10]).isoformat()
        except (ValueError, TypeError) as exc:
            rejected.append({"line": index, "reason": str(exc)})
            continue
        seen.add(row_id)
        accepted.append({"schema": ROW_SCHEMA, "book": mapping["book"], "row_id": row_id,
                         "identifiers": identifiers, "measures": measures, "dimensions": dimensions,
                         "units": dict(mapping.get("units", {})), "book_as_of": book_as_of})
    return accepted, rejected


def row_digest(row, salt: str) -> str:
    """A salted digest of one private row, so receipts can list rows without revealing them."""
    body = json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256((salt + "\n" + body).encode("utf-8")).hexdigest()


def join(rows, snapshot):
    """Attach a canonical id to each row; return (joined, review_queue)."""
    joined, queue = [], []
    for row in rows:
        resolution = snapshot.resolve_identifiers(row["identifiers"])
        if resolution["status"] == "resolved":
            joined.append(dict(row, canonical_id=resolution["id"], resolution_step=resolution["step"]))
        else:
            queue.append({"book": row["book"], "row_id": row["row_id"], "identifiers": row["identifiers"],
                          "status": resolution["status"], "candidates": resolution.get("candidates", []),
                          "detail": resolution.get("detail")})
    return joined, queue
