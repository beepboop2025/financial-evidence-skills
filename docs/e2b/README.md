# Sandboxed LiquiLens jobs on E2B

[![Sandboxes by E2B](https://img.shields.io/badge/sandboxes%20by-E2B-ff8800)](https://e2b.dev)

A LiquiLens research job can run in a fresh [E2B](https://e2b.dev) sandbox.
One sandbox per run, killed on every path, outbound traffic limited to the
hosts the job declares. The package ships one job, `bank_review`.

```sh
pip install "financial-evidence[e2b]"
export E2B_API_KEY=...          # from your E2B dashboard; never commit it
python -m financial_evidence.e2b list
python -m financial_evidence.e2b show bank_review --param slugs=cosmos-ucb   # read the exact code first
python -m financial_evidence.e2b run bank_review --param slugs=cosmos-ucb,au-sfb --out run.json
```

`--local` runs the same code in a local `python -I` subprocess for dry runs.
It has no sandbox isolation and is labelled `local-subprocess` in the envelope.

## What a run returns

```json
{
  "schema": "financial-evidence.e2b-run.v1",
  "job": "bank_review",
  "code_sha256": "…exact program that ran…",
  "params": {"slugs": ["cosmos-ucb"]},
  "hosts": ["api.liquilens.in"],
  "executed_in": "e2b-sandbox",
  "sandbox_id": "…",
  "started_utc": "…",
  "finished_utc": "…",
  "result": {"rows": [{"slug": "cosmos-ucb", "receipt": {"sha256": "…"}}]},
  "limitations": "Research over public records, not a credit rating …"
}
```

Each read inside the job goes through `fetch()`, which refuses any host the job
did not declare and returns a SHA-256 receipt of the bytes it read.

## Rules for jobs

- Parameters are validated before any code exists, then bound into the program
  as JSON (never by string formatting).
- Packages installed in the sandbox must be exact pins (`name==1.2.3`).
- A job that ends without its result line is an error, never an empty answer.
- The E2B key is read from `E2B_API_KEY` only and never reaches the job's code.

## Adding jobs

An installed package adds jobs by declaring a module in the
`financial_evidence.e2b_jobs` entry-point group, for example in its
`pyproject.toml`:

```toml
[project.entry-points."financial_evidence.e2b_jobs"]
my_jobs = "my_package.e2b_jobs"
```

That module registers each job with `financial_evidence.e2b.register` and is
imported the first time the job list is read.

## Status

Built and tested offline with fake sandboxes and local subprocess runs. The
first live E2B run (credits from the E2B for Startups award) waits for the
owner's go-ahead; the egress allowlist in particular should be confirmed on
that first run.
