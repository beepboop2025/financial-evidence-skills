# Customer-side overlay: data flow and join spec

Status: draft, research use only. Version 1 of every contract below.

The overlay lets a customer combine LiquiLens public evidence with their own
private rows (a treasury book, a co-lending exposure list, a counterparty
register) without sending those rows anywhere. It runs where the customer's
data already lives: a laptop, a VM, a container or a scheduled job.

```
 LiquiLens public monitor                       Customer environment (overlay)
 ------------------------                       -----------------------------------------------
 GET /banking/monitoring/institutions/{slug} -> 1. fetch record (fixed URL, bounded, no redirects)
                                                2. confirm canonical id  <- local ontology snapshot
                                                3. clock and gap checks (fail closed)
                                                4. metric history in local SQLite
                                                5. public rules (threshold, change, warning,
                                                   staleness, gap, status, sequential_change)
 Private book (CSV / JSON / SQLite / Parquet) -> 6. adapters -> attachment rows -> join on canonical id
                                                   unresolved, ambiguous, conflicting -> review queue
                                                7. private rules (exposure), gated by public rules
                                                8. fused receipt (public + private partitions, HMAC)
                                                9. new alerts only -> outbox -> signed webhook
                                                   (customer's own https endpoint)
```

Nothing in steps 2 to 9 calls LiquiLens. The private book never leaves the
machine unless the customer sets `receipt_scope: "full"` for their own webhook.

## 1. Join contract: canonical ontology ids

Every join uses a LiquiLens canonical id, for example
`inst:in/rbi/hdfc-bank-limited`. Seven kinds exist: `inst`, `venue`, `instr`,
`event`, `regime`, `source`, `place`.

The monitor's review slug and the canonical id are linked by the ontology key
`review_slug` (for example `hdfc-bank` on `inst:in/rbi/hdfc-bank-limited`), and
every monitor record carries its own `ontology_id`.

Resolution is exact and ordered, matching liquilens.in/ontology:

| Step | Matches | Notes |
|---|---|---|
| 1 | canonical id in the snapshot | an id not in the snapshot is `not_found` |
| 2 | key: `cin`, then `lei`, then `review_slug`, then other keys A to Z | values compared without spaces or case |
| 3 | reviewed label or alias | case and repeated spaces ignored |
| 4 | unique normalized legal name | drops case, punctuation, leading "the", legal-form words; "co-op", "co operative" become "cooperative" |

Rules:

- Two or more matches at a step: `ambiguous`. Never guessed.
- A row with several identifiers: every identifier that resolves must point to
  the same id, otherwise `conflict`.
- `ambiguous`, `conflict` and `not_found` rows go to the customer's review
  queue (`review_queue.csv`). They are not dropped and not joined.
- There is no fuzzy or ranked matching in the join. Ranked suggestions belong
  in a reconciliation tool, and their output still has to be reviewed.

### Snapshot format (`liquilens.ontology-snapshot.v1`)

JSON (`{"schema": ..., "objects": [...]}` or a bare list), JSON Lines or CSV.
Each object: `id`, `label`, optional `kind`, `legal_name`, `keys` (object of
key name to value) and `aliases` (list, or `|`-separated in CSV). CSV keys use
`key_<name>` columns. The snapshot digest goes into every receipt so a join can
be replayed against the same identity data.

## 2. Attachment adapters (`liquilens.attachment-mapping.v1`)

Inputs: CSV or TSV (Excel and most OData clients export this), JSON (a list,
or an OData body with a `value` list), JSON Lines (webhook or stream payloads),
SQLite (one read-only `SELECT`), Parquet (needs pyarrow).

A mapping file declares how columns become one row shape:

```json
{
  "schema": "liquilens.attachment-mapping.v1",
  "book": "treasury-placements",
  "row_id": "Deal",
  "identifiers": {"canonical_id": "LiquiLens ID", "cin": "CIN", "lei": "LEI", "name": "Counterparty"},
  "measures": {"exposure_inr_crore": "Exposure (INR cr)"},
  "dimensions": {"desk": "Desk"},
  "units": {"exposure_inr_crore": "INR_crore"},
  "book_as_of": "2026-12-10"
}
```

Use `book_as_of_column` instead of `book_as_of` when each row carries its own date.

Normalization rules: thousands separators and accounting negatives `(30)` are
read; a blank measure is missing (`null`), never zero; non-finite numbers,
duplicate row ids and rows with no identifier are rejected with a reason.

Output row (`liquilens.attachment-row.v1`): `book`, `row_id`, `identifiers`,
`measures`, `dimensions`, `units`, `book_as_of`; after the join also
`canonical_id` and `resolution_step`.

## 3. Clocks

Public clocks per metric, as served: `period_end`, `published_at`,
`retrieved_at` (when LiquiLens fetched the source) and `available_at` (when
LiquiLens made it available). The overlay requires:

- `period_end` on or before `retrieved_at` and `available_at`;
- `published_at`, when present, between `period_end` and `retrieved_at`;
- no clock later than the run.

A metric that fails is listed in `public.clock_order` and excluded from every
rule, so rules that need it return `unknown`.

Private clocks: each row's `book_as_of` and the run's `extracted_at`. The book
may not be dated after the run, and the oldest row may not be older than
`limits.max_book_age_days` (default 7). If either fails, private rules return
`unknown`.

Staleness of public metrics uses the served `status` (`current` or `overdue`)
and, optionally, a rule's own `max_age_days`.

## 4. Watchlist and rules (`liquilens.watchlist.v1`)

```json
{
  "schema": "liquilens.watchlist.v1",
  "name": "treasury-counterparties",
  "institutions": ["hdfc-bank", "inst:in/rbi/example-bank-limited"],
  "rules": [
    {"id": "gnpa-high", "type": "threshold", "metric": "gnpa_pct", "op": ">=", "value": 3.0},
    {"id": "gnpa-jump", "type": "change", "metric": "gnpa_pct", "op": ">=", "value": 0.5},
    {"id": "served-warning", "type": "warning", "kind": "deterioration"},
    {"id": "stale", "type": "staleness"},
    {"id": "refinancing-blind", "type": "gap", "category": "refinancing"},
    {"id": "exposure-at-risk", "type": "exposure", "measure": "exposure_inr_crore", "op": ">=",
     "value": 100, "requires": ["gnpa-high", "gnpa-jump", "served-warning"]}
  ],
  "limits": {"max_book_age_days": 7},
  "delivery": {"url": "https://hooks.example.internal/liquilens", "secret_env": "LIQUILENS_WEBHOOK_SECRET",
               "key_id": "k1", "receipt_scope": "public"}
}
```

| Rule | Fires when | Unknown when |
|---|---|---|
| `threshold` | a current, clock-valid metric value meets `op value` | metric missing, overdue or clock-broken |
| `change` | latest minus previous reported period meets `op value` (uses local history) | fewer than two periods kept |
| `sequential_change` | noisefloor's descriptive monitor reports `changed` | noisefloor not installed or fewer than 9 periods |
| `warning` | the served record carries a warning of that `kind` | never |
| `staleness` | any metric is overdue or older than `max_age_days`; also when no metrics exist | never |
| `gap` | the category's status is in `statuses` (default `insufficient_visibility`) | category absent |
| `status` | the row status is in `statuses` | never |
| `exposure` (private) | the sum of the measure over joined rows meets `op value` and a `requires` rule fired | a joined row lacks the measure, or book clocks failed |

Every rule is deterministic. `unknown` is never read as calm.

A note on `sequential_change`: for quarterly filings it is slow. With 12
quarters of steady history, a jump from 1% to 4% needs 10 more quarters before
the descriptive monitor reports `changed`. Use `threshold` and `change` as the
primary triggers; keep `sequential_change` for daily or weekly series.

## 5. Dedupe and state

One local SQLite file holds: metric history (`observations`), alerts already
raised (`alerts`), the webhook outbox (`outbox`) and receipts (`receipts`).

Alert key: SHA-256 of the watchlist name, rule id, canonical id, the evidence
ids the rule used (observation ids, served alert ids, category states, or
stable local row keys for private rules) and the value. A rule fires once per
new piece of evidence. The same evidence on the next pass raises nothing.

## 6. Fused receipt (`liquilens.fused-receipt.v1`)

```
schema, receipt_id, issued_at, subject {canonical_id, review_slug, name},
authority {score_authority: false, can_authorize_credit: false,
           execution_authority: false, human_review_required: true},
partitions:
  public:  source {url, schema, policy_version, as_of, public_review_sha256, access_tier},
           rights {scope: public_research, terms, withheld},
           status, priority, latest_period,
           observations [{metric_id, value, unit, period_end, published_at, retrieved_at,
                          available_at, status, observation_id, fact_id, source_document_sha256}],
           served_warnings, gaps, validation, checks, rules
  private: book, clocks {book_as_of_min, book_as_of_max, extracted_at},
           rows [{row_id, book_as_of, resolution_step, row_sha256}], aggregates,
           join {ontology_snapshot_sha256, snapshot_source}, checks, rules,
           salt, rights {scope: internal_only, export: false, redistribute: false}
manifest: {public_sha256, private_sha256}
integrity: {profile: hmac-sha256, key_id, signature}
```

- `receipt_id` is the first 32 hex characters of the SHA-256 of the header plus
  the manifest. The HMAC covers the same plus `receipt_id`.
- The private partition carries a random salt, so `private_sha256` and each
  `row_sha256` reveal nothing about the book.
- `export_public` keeps the public partition, manifest and signature and drops
  the private partition. A key holder can still verify the public part.
- The HMAC key (`LIQUILENS_RECEIPT_KEY`, at least 32 bytes) stays with the
  customer. HMAC shows the receipt was not edited; it does not certify the
  evidence and it is not a public signature.

This contract is separate from the evidence-carrier v1 on purpose: the carrier
only accepts HTTPS sources from the LiquiLens producer fleet, so it cannot hold
private evidence. The right long-term home for this receipt is the
liquilens-evidence-carrier repository, as a v2 profile.

## 7. Webhooks (`liquilens.overlay-alert.v1`)

Body: `type`, `watchlist`, `fired_at`, `subject`, `rule`, `receipt_id`,
`receipt` (public view by default; full only with `receipt_scope: "full"`),
`authority`. With the public scope, a private rule's value and evidence are
removed from the body.

Signing follows Standard Webhooks:

```
webhook-id: msg_<first 32 hex of the alert key>
webhook-timestamp: <unix seconds>
webhook-signature: v1,<base64 HMAC-SHA256(secret, id + "." + timestamp + "." + body)>
```

The secret comes from the environment variable named in `delivery.secret_env`
(raw text of 24 bytes or more, or a `whsec_` secret). URLs must be https; plain
http is accepted only for this machine. No redirects are followed. Failed
deliveries back off (60 seconds doubling, up to 6 hours) and stop after 8 tries.
Receivers check with `financial-evidence-overlay verify-webhook` or any Standard
Webhooks library, and reject timestamps more than five minutes away.

## 8. Commands

```
financial-evidence-overlay resolve --snapshot snapshot.json "HDFC Bank Limited"
financial-evidence-overlay attach  --snapshot snapshot.json --mapping mapping.json --input book.csv --out out/
financial-evidence-overlay watch   --watchlist watchlist.json --state overlay.sqlite \
                                   [--snapshot snapshot.json --book book.csv --mapping mapping.json] \
                                   [--receipts receipts/] [--deliver] [--every 86400] [--fail-on-alert]
financial-evidence-overlay deliver --watchlist watchlist.json --state overlay.sqlite
financial-evidence-overlay receipt verify receipts/<id>.json
financial-evidence-overlay receipt export receipts/<id>.json
financial-evidence-overlay verify-webhook --body body.json --headers headers.json
```

Examples live in `examples/overlay/`.

The shipped `nbfc_quarterly` preset, seeding prior-period comparatives and the weekly
workflow are described in [nbfc-change-alerts.md](nbfc-change-alerts.md):

```
financial-evidence-overlay preset nbfc_quarterly [--param crar_floor=12]
financial-evidence-overlay seed --preset nbfc_quarterly --state overlay.sqlite --comparatives comparatives.json
financial-evidence-overlay run-preset --preset nbfc_quarterly --state overlay.sqlite --out out/
```

## 9. What this does not do

- No streaming. The public monitor is end-of-day; `watch --every` waits at least an hour.
- No ranked or fuzzy matching in the join.
- No score, rating, credit decision or order. Every receipt keeps human review required.
- No upload of private rows. The only outbound calls are the public monitor read and the customer's own webhook.
- Regulatory actions are listed by the monitor as not collected, so no rule here can say an institution has none.
