# Startup credits and the features they power

LiquiLens has startup credits with several infrastructure providers. Each
credit backs one optional feature. Every feature is off until its environment
variables are set, reads its key from the environment only and never writes a
key to a file, a log line or a record. Nothing here changes how the free,
read-only research works when the variables are unset.

| Credit | Feature it powers | Code | Switched on by |
| --- | --- | --- | --- |
| E2B | Research jobs in a fresh sandbox per run, outbound traffic limited to the hosts each job declares | `financial_evidence.e2b` | `E2B_API_KEY` |
| Backblaze B2 or Cloudflare R2 | Content-addressed archive of run envelopes and source documents (one copy per SHA-256) | `financial_evidence.integrations.archive` | `ARCHIVE_S3_ENDPOINT`, `ARCHIVE_S3_BUCKET`, `ARCHIVE_S3_KEY_ID`, `ARCHIVE_S3_SECRET`, optional `ARCHIVE_S3_REGION` |
| PostHog | Opt-in anonymous usage counts: `sandbox_run`, `demo_view`, `packet_built` | `financial_evidence.integrations.telemetry` | `POSTHOG_API_KEY`, optional `POSTHOG_HOST` (`DO_NOT_TRACK=1` turns it off again) |
| Algolia | Search index of disclosure metadata and the coverage list | `financial_evidence.integrations.search_index` | `ALGOLIA_APP_ID`, `ALGOLIA_ADMIN_KEY`, `ALGOLIA_INDEX` |
| Databricks | JSON Lines (and Parquet) folder ready for Auto Loader or a Marketplace listing | `financial_evidence.integrations.databricks_export` | `DATABRICKS_EXPORT_DIR` or `--export DIR` |
| Azure Document Intelligence | Second OCR engine for reading filings twice | built in a separate branch, not in this one | see that branch |

Algolia's startup coupon only applies on the Grow or Grow Plus plan.

## Using it

```sh
python -m financial_evidence.e2b run bank_review --param slugs=cosmos-ucb --out run.json
python -m financial_evidence.integrations status
python -m financial_evidence.integrations publish run.json --all --dry-run   # shows what would be sent, no network
python -m financial_evidence.integrations publish run.json --all
python -m financial_evidence.integrations publish run.json --archive --document filing.pdf
```

Each step runs only when its variables are set and is reported as skipped
otherwise. A partly configured integration is an error that names the missing
variables, so a typo never silently turns a feature off. `status` shows on or
off for each one and never prints a value.

Optional installs: `pip install "financial-evidence[archive]"` adds boto3 (the
archive also works without it through a built-in Signature Version 4 client),
and `pip install "financial-evidence[parquet]"` adds pyarrow for the Parquet
copy. Search and usage events use plain HTTPS and need no extra.

## What each one sends

- **Archive.** The envelope as canonical JSON under `envelopes/<sha256>.json`
  and each source document's exact bytes under `documents/<sha256>`. Object
  metadata is limited to the schema, job name and code hash (envelopes) or the
  SHA-256 (documents). An object that already exists is not uploaded again.
  For B2 the region is read from the endpoint; for R2 it is `auto`.
- **Usage events.** Only the three event names above and only five
  properties: `job`, `executed_in`, `duration_ms`, `status` and `count`. Each
  value is checked (a job name, a known place of execution, whole numbers, a
  known status); anything else is dropped before the request is built.
  Parameters, institution slugs, URLs and results are never sent. The id is a
  random value per process. Events ask PostHog not to build a person profile
  and not to look up a location. The default host is the US cloud; set
  `POSTHOG_HOST=https://eu.i.posthog.com` for the EU cloud.
- **Search index.** One coverage record per institution and one record per
  institution, reporting period and metric. A record holds the issuer name,
  sector, reporting period, metric name and whether it was observed, the
  source URL and SHA-256 of the record read, the publication date and the
  explicit gaps. Figures stay in the receipted envelope and raw document text
  is never indexed. Record ids are a hash of job, institution, period and
  metric, so a re-run replaces records instead of adding copies. The current
  bank review rows carry no publication date, so that field is `null` with
  `publication_date_status: "needs_source"` and a `publication_date_needs_source`
  gap until a job supplies it.
- **Databricks export.** Local files only, in this layout:
  `<root>/<job>/date=YYYY-MM-DD/<code_sha256>-<started>.jsonl`. The first line
  describes the run, then one line per result row. Point Auto Loader at the
  root with `cloudFiles.format` set to `json` and `pathGlobFilter` set to
  `*.jsonl`. The Parquet copy, when pyarrow is installed, uses a flat schema
  with nested values as JSON text. Files are written atomically and never
  overwritten with different content.

## The owner's steps

These are deliberately not automated:

- Creating accounts, buckets, projects, indexes and keys with each provider,
  and keeping the keys in a secret store rather than in the repository.
- Accepting any provider terms, choosing or upgrading a plan (for Algolia, the
  Grow or Grow Plus plan the coupon needs) and adding a payment method.
- Scoping keys narrowly: a B2 application key or R2 token limited to the
  archive bucket, an Algolia key limited to adding and deleting objects on the
  one index, and the PostHog project key (never a personal key).
- In PostHog, turning on the project setting that discards client IP data if
  you want that on top of the per-event flags.
- Uploading the export folder to a Databricks volume or cloud bucket, and
  setting up Auto Loader, a table or a Marketplace listing.
- Telling users that usage events exist and how to turn them off, before
  setting `POSTHOG_API_KEY` in any build that others run.

## Status

Built and tested offline with fake clients. No call to Backblaze, Cloudflare,
PostHog, Algolia or Databricks has been made. The Signature Version 4 signer
is checked against the published AWS test vectors; the first live upload to
B2 or R2 should still be confirmed by hand.
