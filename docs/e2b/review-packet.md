# Review packets (job `review_packet`)

A review packet is a handoff for a human reviewer. For each institution it
gathers what LiquiLens publishes about it, keeps the source and as-of date
next to every figure, and lists every gap one by one. It is not a score, a
rating, a credit opinion or a supervisory finding, and it never fills a gap.

```sh
python -m financial_evidence.e2b show review_packet --param slugs=muthoot-finance,manappuram-finance
E2B_API_KEY=... python -m financial_evidence.e2b run review_packet \
  --param slugs=muthoot-finance,manappuram-finance --out run.json
python -c "import json; from financial_evidence.e2b.review_packet import markdown_from_envelope; \
print(markdown_from_envelope(json.load(open('run.json'))))" > packet.md
```

`--local` runs the same program in a local subprocess, which needs a machine
that can reach `api.liquilens.in`.

## Parameters

| Name | Kind | Default | Meaning |
| --- | --- | --- | --- |
| `slugs` | list | required | One to ten LiquiLens institution slugs. |
| `packet_url` | str | none | The REST route of the LiquiLens review packet, with `{slug}` where the slug goes. Off until the owner supplies it. |
| `include_monitor` | bool | true | Read the monitoring watchlist. |
| `include_board` | bool | true | Read the Failure Radar board. |

## What it reads

Every read goes through the sandbox's `fetch()`, so it is limited to
`api.liquilens.in` and gets a SHA-256 receipt.

| Read | Route | Where the route comes from |
| --- | --- | --- |
| Institution record, one per slug | `/api/experimental/v1/banking/institutions/<slug>` | `jobs.py` (`bank_review`) |
| Monitoring watchlist, five slugs per read | `/api/experimental/v1/banking/monitoring/watchlist?slugs=a,b` | `workflows.py` (`MONITOR`) |
| Failure Radar board, once per run | `/api/failure-radar/board` | `core.py` and the routing reference |
| Upstream review packet, one per slug | `packet_url` | Supplied by the owner; this repo has no REST route for it |

The review packet itself is served by the LiquiLens MCP tool
`institution_review_packet`. Its REST route is not recorded anywhere in this
repo, so the job does not guess one: it reads the packet only when
`packet_url` is given.

## Coverage, and the `not_covered` case

LiquiLens serves its own review packet only for names with a fresh vetted
Failure Radar dossier (the board rows). This is a server design choice. In
the live checks on 12 December 2026, `muthoot-finance` came back `covered`,
while Manappuram Finance and Kalupur Commercial Co-op Bank came back
`not_covered`.

The packet's `coverage.review_packet` block says how coverage was decided:

| `status` | `basis` | When |
| --- | --- | --- |
| `covered` or `not_covered` | `review_packet` | `packet_url` was read and reported one of these (also when it came with an HTTP error and a JSON body). |
| `unavailable` | `review_packet` | `packet_url` was given but the read failed. |
| `not_covered` | `failure_radar_board` | No packet read, and the slug is not on the board. |
| `unknown` | `failure_radar_board` | No packet read, and the slug is on the board (dossier freshness is not confirmed). |
| `unknown` | `none` | Neither the packet nor a recognisable board was read. |

A `not_covered` name still gets a full packet built from the institution
record, the monitor and the board, and the `not_covered` state is listed as a
gap.

## What a packet holds

- `identity`: slug, name (and whether it came from the record or the
  monitor), institution type, sector.
- `period`: the record's period end, publication date and availability date,
  plus the monitor's latest period and as-of date.
- `coverage`: the review packet block above, board listing, monitor status,
  and whether the record was read.
- `metrics`: one row per metric in the record. A value is shown only when the
  record marks it `observed` and gives a finite number, and the record's
  rights allow republishing. Each row carries `as_of` and `source`, with a
  `*_basis` field saying whether they came from the metric or from the
  record.
- `gaps`: every missing or withheld item, with area, field, status, reason
  and origin. Examples: a metric not disclosed, a core ratio (GNPA, NNPA,
  CRAR) absent from the record, a figure without a date or source, a monitor
  gap, a record that could not be read, a `not_covered` packet, and no
  supervisory notes in the reads.
- `supervisory_notes`: anything under the record's or packet's enforcement or
  supervisory keys (`enforcement`, `enforcement_actions`, `penalties`,
  `supervisory`, `supervisory_actions`, `supervisory_notes`,
  `regulatory_actions`, `pca`, `saf`), copied as bounded data with its origin.
  When none are present that absence is a gap, not a clean bill.
- `receipts`: URL, SHA-256, retrieval time and size of every read used.
- `disclaimer`: fixed text, the same in every packet.

The job's result also carries `markdown`, the same packets rendered as
Markdown, and a count of review-packet coverage states. Upstream text in the
Markdown is collapsed to one line, clipped, and has pipes and angle brackets
neutralised.

## Limits and assumptions to confirm

- The board's row list is assumed to sit under `rows`, `institutions`,
  `board` or `items` with a `slug` on each row. If the shape differs, board
  listing comes back `null` and coverage falls to `unknown`.
- The supervisory key names above are a guess at the record's vocabulary.
  The job only copies keys that exist; it never infers a note.
- Slugs are assumed to be the same across the institution, monitor, board
  and packet routes.
- Pure functions are tested offline with synthetic records; no live run has
  been made from this branch.
