"""financial-evidence-overlay: run the customer-side overlay from a shell or a scheduler."""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import secrets
import sys
import time

from .adapters import join, load_mapping, normalize, read_source
from .comparatives import ComparableState, report_markdown, run_preset, seed_comparatives
from .loop import run_once
from .ontology import Snapshot
from .presets import available, load_preset, render
from .receipt import export_public, key_from_env, verify
from .watch import State, deliver, load_watchlist, secret_from_env, verify_webhook


def _print(value):
    print(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False))


def _book(args, snapshot):
    if not args.book:
        return None, []
    if not args.mapping:
        raise SystemExit("--book needs --mapping")
    rows, rejected = normalize(read_source(args.book, query=args.query), load_mapping(args.mapping))
    return rows, rejected


def cmd_resolve(args):
    snapshot = Snapshot.load(args.snapshot)
    _print({"snapshot_sha256": snapshot.sha256, "results": [snapshot.resolve(q) for q in args.query]})


def cmd_attach(args):
    snapshot = Snapshot.load(args.snapshot)
    rows, rejected = normalize(read_source(args.input, query=args.query), load_mapping(args.mapping))
    joined, queue = join(rows, snapshot)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "joined.jsonl").open("w", encoding="utf-8") as handle:
        for row in joined:
            handle.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
    with (out / "review_queue.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["book", "row_id", "status", "candidates", "detail", "identifiers"])
        for item in queue:
            writer.writerow([item["book"], item["row_id"], item["status"], "|".join(item["candidates"]),
                             item["detail"] or "", json.dumps(item["identifiers"], sort_keys=True)])
    (out / "rejected.json").write_text(json.dumps(rejected, indent=2), encoding="utf-8")
    _print({"joined": len(joined), "review_queue": len(queue), "rejected": len(rejected),
            "snapshot_sha256": snapshot.sha256, "out": str(out)})


def cmd_watch(args):
    watchlist = load_watchlist(args.watchlist)
    snapshot = Snapshot.load(args.snapshot) if args.snapshot else None
    book, rejected = _book(args, snapshot)
    key = key_from_env()
    delivery = watchlist.get("delivery") or {}
    secret = secret_from_env(delivery.get("secret_env", "LIQUILENS_WEBHOOK_SECRET")) if (delivery and args.deliver) else None
    state = State(args.state)
    while True:
        summary = run_once(watchlist, state=state, key=key, key_id=args.key_id, snapshot=snapshot,
                           book=book, secret=secret)
        summary["book_rejected_rows"] = len(rejected)
        if args.receipts:
            folder = Path(args.receipts)
            folder.mkdir(parents=True, exist_ok=True)
            for subject in summary["subjects"]:
                if subject.get("receipt_id"):
                    receipt = state.receipt(subject["receipt_id"])
                    (folder / f"{subject['receipt_id']}.json").write_text(
                        json.dumps(receipt, indent=2, sort_keys=True), encoding="utf-8")
        _print(summary)
        if not args.every:
            return 1 if args.fail_on_alert and any(s.get("new_alerts") for s in summary["subjects"]) else 0
        time.sleep(max(args.every, 3600))


def cmd_deliver(args):
    watchlist = load_watchlist(args.watchlist)
    delivery = watchlist.get("delivery") or {}
    if not delivery:
        raise SystemExit("this watchlist has no delivery block")
    state = State(args.state)
    secret = secret_from_env(delivery.get("secret_env", "LIQUILENS_WEBHOOK_SECRET"))
    _print({"deliveries": deliver(state, secret), "outbox": state.outbox_counts()})


def cmd_receipt(args):
    receipt = json.loads(Path(args.file).read_text(encoding="utf-8"))
    if args.action == "export":
        _print(export_public(receipt))
        return 0
    problems = verify(receipt, key_from_env())
    _print({"receipt_id": receipt.get("receipt_id"), "intact": not problems, "problems": problems})
    return 0 if not problems else 1


def cmd_verify_webhook(args):
    body = Path(args.body).read_bytes()
    headers = json.loads(Path(args.headers).read_text(encoding="utf-8"))
    ok = verify_webhook(headers, body, secret_from_env(args.secret_env), now=args.now)
    _print({"valid": ok})
    return 0 if ok else 1


def _params(pairs):
    params = {}
    for pair in pairs or []:
        name, sep, raw = pair.partition("=")
        if not sep or not name.strip():
            raise ValueError(f"--param takes name=value, not {pair!r}")
        try:
            params[name.strip()] = float(raw)
        except ValueError:
            raise ValueError(f"--param {name.strip()} needs a number, not {raw!r}") from None
    return params


def _institutions(text):
    if not text:
        return None
    return [item.strip() for item in text.split(",") if item.strip()] or None


def cmd_preset(args):
    if args.name is None:
        _print({"presets": available()})
        return 0
    preset = load_preset(args.name)
    watchlist, effective = render(preset, institutions=_institutions(args.institutions), params=_params(args.param))
    _print({"preset": preset["preset"], "parameters": effective,
            "parameter_specs": preset["parameters"], "series": preset["series"],
            "comparison": preset["comparison"], "watchlist": watchlist})
    return 0


def cmd_seed(args):
    series = load_preset(args.preset)["series"] if args.preset else None
    snapshot = Snapshot.load(args.snapshot) if args.snapshot else None
    state = ComparableState(args.state, series=series)
    summary = seed_comparatives(state, args.comparatives, series=series, snapshot=snapshot, dry_run=args.dry_run)
    summary["preset"] = args.preset
    _print(summary)
    return 1 if summary["refused"] else 0


def cmd_run_preset(args):
    try:
        key, key_id, key_note = key_from_env(), args.key_id, "LIQUILENS_RECEIPT_KEY"
    except ValueError:
        if not args.ephemeral_key_if_missing:
            raise
        key, key_id = secrets.token_bytes(32), "ephemeral"
        key_note = "ephemeral: LIQUILENS_RECEIPT_KEY was not set, so these receipts cannot be verified after this run"
    url = os.environ.get(args.webhook_url_env, "").strip() if args.webhook_url_env else ""
    secret = os.environ.get(args.secret_env, "") if args.secret_env else ""
    snapshot = Snapshot.load(args.snapshot) if args.snapshot else None
    state = ComparableState(args.state)
    result = run_preset(args.preset, state=state, key=key, key_id=key_id,
                        institutions=_institutions(args.institutions), params=_params(args.param),
                        snapshot=snapshot, webhook_url=url or None, secret=secret or None)
    result["receipt_key"] = key_note
    if args.out:
        out = Path(args.out)
        (out / "receipts").mkdir(parents=True, exist_ok=True)
        for subject in result["run"]["subjects"]:
            if subject.get("receipt_id"):
                (out / "receipts" / f"{subject['receipt_id']}.json").write_text(
                    json.dumps(state.receipt(subject["receipt_id"]), indent=2, sort_keys=True), encoding="utf-8")
        (out / "alerts.json").write_text(json.dumps(result["alerts"], indent=2, sort_keys=True), encoding="utf-8")
        (out / "summary.json").write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
        (out / "report.md").write_text(report_markdown(result), encoding="utf-8")
    _print(result)
    return 1 if args.fail_on_alert and result["alerts"] else 0


def parser():
    root = argparse.ArgumentParser(prog="financial-evidence-overlay",
                                   description="Join your own rows to LiquiLens public evidence inside your environment.")
    sub = root.add_subparsers(dest="command", required=True)

    p = sub.add_parser("resolve", help="resolve names or keys to canonical ids from a local snapshot")
    p.add_argument("--snapshot", required=True)
    p.add_argument("query", nargs="+")
    p.set_defaults(func=cmd_resolve)

    p = sub.add_parser("attach", help="normalize and join a private file; unresolved rows go to a review queue")
    p.add_argument("--snapshot", required=True)
    p.add_argument("--mapping", required=True)
    p.add_argument("--input", required=True)
    p.add_argument("--query", help="SELECT query for a SQLite input")
    p.add_argument("--out", default="overlay-out")
    p.set_defaults(func=cmd_attach)

    p = sub.add_parser("watch", help="run one pass (or a daily loop) over a watchlist")
    p.add_argument("--watchlist", required=True)
    p.add_argument("--state", required=True, help="local SQLite file for history, alerts and the outbox")
    p.add_argument("--snapshot")
    p.add_argument("--book", help="private rows (CSV, JSON, JSONL, SQLite or Parquet)")
    p.add_argument("--mapping")
    p.add_argument("--query")
    p.add_argument("--key-id", default="local-1")
    p.add_argument("--receipts", help="folder to write each receipt as JSON")
    p.add_argument("--deliver", action="store_true", help="send queued webhooks now")
    p.add_argument("--every", type=int, help="repeat every N seconds (at least 3600)")
    p.add_argument("--fail-on-alert", action="store_true", help="exit 1 when a new alert was raised")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("deliver", help="send webhooks waiting in the outbox")
    p.add_argument("--watchlist", required=True)
    p.add_argument("--state", required=True)
    p.set_defaults(func=cmd_deliver)

    p = sub.add_parser("receipt", help="verify a receipt or export its public view")
    p.add_argument("action", choices=["verify", "export"])
    p.add_argument("file")
    p.set_defaults(func=cmd_receipt)

    p = sub.add_parser("verify-webhook", help="check a received webhook's signature")
    p.add_argument("--body", required=True)
    p.add_argument("--headers", required=True)
    p.add_argument("--secret-env", default="LIQUILENS_WEBHOOK_SECRET")
    p.add_argument("--now", type=float)
    p.set_defaults(func=cmd_verify_webhook)

    p = sub.add_parser("preset", help="list shipped presets, or show one rendered as a watchlist")
    p.add_argument("name", nargs="?")
    p.add_argument("--institutions", help="comma-separated review slugs or canonical ids")
    p.add_argument("--param", action="append", help="override a threshold, for example crar_floor=12")
    p.set_defaults(func=cmd_preset)

    p = sub.add_parser("seed", help="load prior-period comparatives from an issuer filings JSON file")
    p.add_argument("--state", required=True, help="local SQLite file for history, alerts and the outbox")
    p.add_argument("--comparatives", required=True, help="JSON list of records, or an object with a records list")
    p.add_argument("--preset", help="only seed this preset's series, with its scope and unit checks")
    p.add_argument("--snapshot", help="ontology snapshot to resolve entities to canonical ids")
    p.add_argument("--dry-run", action="store_true", help="check and report without writing")
    p.set_defaults(func=cmd_seed)

    p = sub.add_parser("run-preset", help="run one pass of a shipped preset with comparable history")
    p.add_argument("--preset", default="nbfc_quarterly")
    p.add_argument("--state", required=True)
    p.add_argument("--institutions", help="comma-separated review slugs or canonical ids (default: the preset's)")
    p.add_argument("--param", action="append", help="override a threshold, for example crar_floor=12")
    p.add_argument("--snapshot")
    p.add_argument("--key-id", default="local-1")
    p.add_argument("--ephemeral-key-if-missing", action="store_true",
                   help="use a one-run receipt key when LIQUILENS_RECEIPT_KEY is not set")
    p.add_argument("--webhook-url-env", default="LIQUILENS_NBFC_WEBHOOK_URL",
                   help="environment variable holding the webhook URL; unset means alerts are only written")
    p.add_argument("--secret-env", default="LIQUILENS_WEBHOOK_SECRET",
                   help="environment variable holding the webhook signing secret; unset means no posting")
    p.add_argument("--out", help="folder for summary.json, alerts.json, report.md and receipts/")
    p.add_argument("--fail-on-alert", action="store_true", help="exit 1 when a new alert was raised")
    p.set_defaults(func=cmd_run_preset)

    return root


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        return args.func(args) or 0
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
