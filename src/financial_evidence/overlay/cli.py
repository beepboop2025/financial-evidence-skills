"""financial-evidence-overlay: run the customer-side overlay from a shell or a scheduler."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys
import time

from .adapters import join, load_mapping, normalize, read_source
from .loop import run_once
from .ontology import Snapshot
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
