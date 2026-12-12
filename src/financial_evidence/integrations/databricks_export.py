"""Write run envelopes and their rows as files Databricks can pick up.

Layout, one file per run:

  <root>/<job>/date=YYYY-MM-DD/<code_sha256>-<started>.jsonl

``date`` and ``started`` come from the run's started_utc in UTC. The first
line describes the run (the envelope without its result); each following
line is one result row, or one line holding the whole result for jobs that
return no rows. Every line carries ``record_type``, ``job``, ``code_sha256``
and ``started_utc`` so a table built from the folder can be joined back to
the archived envelope. The layout suits Databricks Auto Loader (cloudFiles,
format json, ``pathGlobFilter`` ``*.jsonl``) and a Delta Sharing or
Marketplace listing built from the resulting table.

When pyarrow is installed, a Parquet copy with a flat, stable schema is
written next to each file (nested values as JSON text).

Local filesystem only. Uploading the folder to a volume or cloud bucket is the
owner's step. Turn it on with DATABRICKS_EXPORT_DIR or pass the folder
directly. Files are written atomically and never overwritten with different
content.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import importlib
import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping

from .common import Disabled, IntegrationError, check_envelope, result_rows

SERVICE = "databricks export"
ENV = "DATABRICKS_EXPORT_DIR"
EXPORT_SCHEMA = "financial-evidence.databricks-export.v1"
FLAT_COLUMNS = ("export_schema", "record_type", "job", "code_sha256", "started_utc", "finished_utc",
                "executed_in", "sandbox_id", "row_index", "payload_json")


def root_from_env(environ: Mapping[str, str] | None = None) -> Path | None:
    env = os.environ if environ is None else environ
    value = (env.get(ENV) or "").strip()
    return Path(value).expanduser() if value else None


def enabled(environ: Mapping[str, str] | None = None) -> bool:
    return root_from_env(environ) is not None


def _started(envelope: Mapping[str, Any]) -> datetime:
    try:
        value = datetime.fromisoformat(str(envelope["started_utc"]).replace("Z", "+00:00"))
    except ValueError:
        raise IntegrationError("started_utc is not an ISO 8601 time") from None
    if value.tzinfo is None:
        raise IntegrationError("started_utc must carry a time zone")
    return value.astimezone(timezone.utc)


def relative_path(envelope: Mapping[str, Any]) -> Path:
    """<job>/date=YYYY-MM-DD/<code_sha256>-<started>.jsonl for one envelope."""
    envelope = check_envelope(dict(envelope))
    started = _started(envelope)
    stamp = started.strftime("%Y%m%dT%H%M%S%fZ")
    return Path(envelope["job"]) / f"date={started:%Y-%m-%d}" / f"{envelope['code_sha256']}-{stamp}.jsonl"


def export_records(envelope: Mapping[str, Any]) -> list[dict]:
    envelope = check_envelope(dict(envelope))
    keys = {"export_schema": EXPORT_SCHEMA, "job": envelope["job"], "code_sha256": envelope["code_sha256"],
            "started_utc": envelope["started_utc"]}
    rows = result_rows(envelope)
    run = {name: value for name, value in envelope.items() if name != "result"}
    run["row_count"] = len(rows)
    records = [{"record_type": "run", **keys, "run": run}]
    if rows:
        records.extend({"record_type": "row", **keys, "row_index": index, "row": row}
                       for index, row in enumerate(rows))
    else:
        records.append({"record_type": "result", **keys, "result": envelope["result"]})
    return records


def _line(record: Mapping[str, Any]) -> str:
    return json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def flat_records(records: list[dict], envelope: Mapping[str, Any]) -> list[dict]:
    """One flat row per record for Parquet: fixed columns, nested values as JSON text."""
    flat = []
    for record in records:
        payload = record.get("run") or record.get("row") or record.get("result")
        flat.append({
            "export_schema": EXPORT_SCHEMA,
            "record_type": record["record_type"],
            "job": record["job"],
            "code_sha256": record["code_sha256"],
            "started_utc": str(envelope.get("started_utc")),
            "finished_utc": None if envelope.get("finished_utc") is None else str(envelope["finished_utc"]),
            "executed_in": None if envelope.get("executed_in") is None else str(envelope["executed_in"]),
            "sandbox_id": None if envelope.get("sandbox_id") is None else str(envelope["sandbox_id"]),
            "row_index": record.get("row_index"),
            "payload_json": _line(payload if payload is not None else {}),
        })
    return flat


def _pyarrow_writer() -> Callable[[list[dict], Path], None] | None:
    try:
        pyarrow = importlib.import_module("pyarrow")
        parquet = importlib.import_module("pyarrow.parquet")
    except ImportError:
        return None

    def write(rows: list[dict], path: Path) -> None:
        schema = pyarrow.schema([(name, pyarrow.int64() if name == "row_index" else pyarrow.string())
                                 for name in FLAT_COLUMNS])
        parquet.write_table(pyarrow.Table.from_pylist(rows, schema=schema), str(path))

    return write


def _write_atomic(path: Path, write: Callable[[Path], None]) -> None:
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        write(temp)
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


@dataclass(frozen=True)
class ExportResult:
    path: Path
    lines: int
    written: bool
    parquet_path: Path | None = None
    note: str = ""


def export_envelope(envelope: Mapping[str, Any], root: str | os.PathLike | None = None, *,
                    environ: Mapping[str, str] | None = None,
                    parquet_writer: Callable[[list[dict], Path], None] | None | bool = None) -> ExportResult:
    """Write one run to the folder. Same run twice is a no-op; a different file at the same path is an error.

    ``parquet_writer``: None picks pyarrow when installed, False turns Parquet off,
    or pass a callable(rows, path) to write it yourself.
    """
    base = Path(root).expanduser() if root is not None else root_from_env(environ)
    if base is None:
        raise Disabled(SERVICE, (ENV,))
    envelope = check_envelope(dict(envelope))
    target = base / relative_path(envelope)
    records = export_records(envelope)
    text = "".join(_line(record) + "\n" for record in records)
    data = text.encode("utf-8")
    written = True
    if target.exists():
        if target.read_bytes() != data:
            raise IntegrationError(f"{target} already exists with different content; refusing to overwrite")
        written = False
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(target, lambda temp: temp.write_bytes(data))
    parquet_path, note = None, ""
    if parquet_writer is None:
        writer = _pyarrow_writer()
        if writer is None:
            note = "parquet skipped (pyarrow not installed)"
    else:
        writer = parquet_writer or None
    if writer is not None:
        parquet_path = target.with_suffix(".parquet")
        if not parquet_path.exists():
            rows = flat_records(records, envelope)
            try:
                _write_atomic(parquet_path, lambda temp: writer(rows, temp))
            except Exception as exc:  # JSON Lines is the record of truth; Parquet is a convenience copy
                parquet_path, note = None, f"parquet skipped ({type(exc).__name__})"
    return ExportResult(target, len(records), written, parquet_path, note)
