"""Command line for the optional integrations.

  python -m financial_evidence.integrations status
  python -m financial_evidence.integrations publish run.json --all
  python -m financial_evidence.integrations publish run.json --archive --document filing.pdf
  python -m financial_evidence.integrations publish run.json --index --telemetry --export ./export
  python -m financial_evidence.integrations publish run.json --all --dry-run

Each step runs only when its environment variables are set; otherwise it is
reported as skipped. --dry-run shows what each step would send or write and
makes no network call. Keys and other values are never printed.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import Callable, Mapping

from . import archive, databricks_export, search_index, status, telemetry
from .common import IntegrationError, load_envelope, result_rows


def _receipts(envelope: Mapping) -> set[str]:
    return {str((row.get("receipt") or {}).get("sha256")) for row in result_rows(envelope)
            if isinstance(row.get("receipt"), dict)}


def _archive(envelope, documents, env, dry_run, say: Callable[[str], None]):
    receipts = _receipts(envelope)
    if dry_run:
        body = archive.canonical_json(envelope)
        say(f"archive (dry run): would store {archive.envelope_key(archive.sha256_hex(body))} ({len(body)} bytes)")
        for path in documents:
            data = Path(path).read_bytes()
            digest = archive.sha256_hex(data)
            note = "matches a receipt in this run" if digest in receipts else "not referenced by this run"
            say(f"archive (dry run): would store {archive.document_key(digest)} ({len(data)} bytes, {note})")
        return
    config = archive.config_from_env(env)
    if config is None:
        say(f"archive: skipped, off (set {', '.join(archive.REQUIRED)})")
        return
    client = archive.make_client(config)
    stored = archive.archive_envelope(envelope, client=client)
    say(f"archive: {stored.status} {stored.key} ({stored.size} bytes)")
    for path in documents:
        stored = archive.archive_document(path, client=client)
        note = "matches a receipt in this run" if stored.sha256 in receipts else "not referenced by this run"
        say(f"archive: {stored.status} {stored.key} ({stored.size} bytes, {note})")


def _index(envelope, env, dry_run, say):
    records = search_index.records_from_envelope(envelope)
    if not records:
        say(f"index: nothing to index for job {envelope['job']}")
        return
    kinds = {kind: sum(1 for record in records if record["record_type"] == kind)
             for kind in ("disclosure_metric", "coverage")}
    summary = f"{len(records)} records ({kinds['disclosure_metric']} metric, {kinds['coverage']} coverage)"
    if dry_run:
        say(f"index (dry run): would send {summary}")
        return
    config = search_index.config_from_env(env)
    if config is None:
        say(f"index: skipped, off (set {', '.join(search_index.REQUIRED)})")
        return
    result = search_index.index_records(records, config=config)
    tasks = f", task {', '.join(str(task) for task in result.task_ids)}" if result.task_ids else ""
    say(f"index: sent {summary} to index {result.index}{tasks}")


def _telemetry(envelope, env, dry_run, say):
    event, properties = telemetry.event_from_envelope(envelope)
    if dry_run:
        kept, dropped = telemetry.clean_properties(properties)
        say(f"telemetry (dry run): would send {event} {kept}" + (f", dropping {dropped}" if dropped else ""))
        return
    result = telemetry.capture(event, properties, environ=env)
    if result.reason == "off":
        reason = "DO_NOT_TRACK is set" if telemetry._do_not_track(env) else f"set {', '.join(telemetry.REQUIRED)}"
        say(f"telemetry: skipped, off ({reason})")
    elif result.sent:
        say(f"telemetry: sent {event} with {', '.join(sorted(result.properties))}")
    else:
        say(f"telemetry: {result.reason}")  # best effort; never fails the command


def _export(envelope, root, env, dry_run, say):
    base = root or databricks_export.root_from_env(env)
    if dry_run:
        where = os.path.join(str(base or "<root>"), str(databricks_export.relative_path(envelope)))
        say(f"export (dry run): would write {where} ({len(databricks_export.export_records(envelope))} lines)")
        return
    if base is None:
        say(f"export: skipped, off (pass --export DIR or set {databricks_export.ENV})")
        return
    result = databricks_export.export_envelope(envelope, base)
    say(f"export: {'wrote' if result.written else 'unchanged'} {result.path} ({result.lines} lines)")
    if result.parquet_path:
        say(f"export: parquet {result.parquet_path}")
    elif result.note:
        say(f"export: {result.note}")


def main(argv=None, *, environ: Mapping[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(prog="python -m financial_evidence.integrations", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="show which integrations are on")
    publish = sub.add_parser("publish", help="archive, index, count or export one run envelope")
    publish.add_argument("envelope", help="a run envelope JSON file (python -m financial_evidence.e2b run ... --out)")
    publish.add_argument("--archive", action="store_true", help="store the envelope in the S3-compatible archive")
    publish.add_argument("--document", action="append", default=[], metavar="FILE",
                         help="also archive this source document (implies --archive); repeatable")
    publish.add_argument("--index", action="store_true", help="send disclosure metadata to the Algolia index")
    publish.add_argument("--telemetry", action="store_true", help="send one anonymous sandbox_run event")
    publish.add_argument("--export", metavar="DIR", help="write the Databricks folder layout under DIR")
    publish.add_argument("--all", action="store_true", help="every step that is configured")
    publish.add_argument("--dry-run", action="store_true", help="show what would happen; no network calls")
    args = parser.parse_args(argv)

    if args.command == "status":
        for name, state in status(env).items():
            print(f"{name}: {state}")
        return 0

    try:
        envelope = load_envelope(args.envelope)
    except IntegrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for path in args.document:
        if not os.path.isfile(path):
            print(f"error: no such document: {path}", file=sys.stderr)
            return 2
    steps = []
    if args.archive or args.document or args.all:
        steps.append(("archive", lambda: _archive(envelope, args.document, env, args.dry_run, print)))
    if args.index or args.all:
        steps.append(("index", lambda: _index(envelope, env, args.dry_run, print)))
    if args.telemetry or args.all:
        steps.append(("telemetry", lambda: _telemetry(envelope, env, args.dry_run, print)))
    if args.export or args.all:
        steps.append(("export", lambda: _export(envelope, args.export, env, args.dry_run, print)))
    if not steps:
        print("error: nothing to do; pass --archive, --index, --telemetry, --export DIR or --all", file=sys.stderr)
        return 2
    failed = 0
    for name, step in steps:
        try:
            step()
        except IntegrationError as exc:
            failed += 1
            print(f"{name}: failed: {exc}")
    return 2 if failed else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
