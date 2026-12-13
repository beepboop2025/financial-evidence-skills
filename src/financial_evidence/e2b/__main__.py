"""Command line: python -m financial_evidence.e2b list | show JOB | run JOB [--local].

Examples:
  python -m financial_evidence.e2b list
  python -m financial_evidence.e2b show bank_review --param slugs=cosmos-ucb,au-sfb
  E2B_API_KEY=... python -m financial_evidence.e2b run bank_review --param slugs=cosmos-ucb
"""

from __future__ import annotations

import argparse
import json
import sys

from . import jobs
from .runner import SandboxError, run_job, run_local


def parse_params(spec: jobs.JobSpec, pairs: list[str]) -> dict:
    params = {}
    for pair in pairs:
        name, sep, raw = pair.partition("=")
        if not sep or name not in spec.params:
            raise SystemExit(f"--param takes NAME=VALUE with NAME one of {sorted(spec.params)}")
        kind = spec.params[name]
        if kind == "list":
            params[name] = [item for item in raw.split(",") if item]
        elif kind == "int":
            params[name] = int(raw)
        elif kind == "float":
            params[name] = float(raw)
        elif kind == "bool":
            params[name] = raw.lower() in ("1", "true", "yes")
        elif kind == "json":
            params[name] = json.loads(raw)
        else:
            params[name] = raw
    return params


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m financial_evidence.e2b", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list the registered jobs")
    for name in ("show", "run"):
        command = sub.add_parser(name, help=f"{name} a job")
        command.add_argument("job")
        command.add_argument("--param", action="append", default=[], metavar="NAME=VALUE")
        if name == "run":
            command.add_argument("--local", action="store_true",
                                 help="run in a local python -I subprocess instead of an E2B sandbox (no isolation)")
            command.add_argument("--out", help="write the run envelope to this file")
    args = parser.parse_args(argv)
    if args.command == "list":
        print(json.dumps(jobs.list_jobs(), indent=2))
        return 0
    spec = jobs.get(args.job)
    job = jobs.build(args.job, **parse_params(spec, args.param))
    if args.command == "show":
        print(f"# job {job.name}  sha256 {job.code_sha256}  hosts {', '.join(job.egress) or 'none'}")
        print(job.code)
        return 0
    try:
        envelope = run_local(job) if args.local else run_job(job)
    except SandboxError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(envelope, indent=2, sort_keys=True)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
