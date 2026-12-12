# Co-operative census audit (job `census`)

Audits NAFSCOB co-operative census rows for one state (Rajasthan by default)
and returns a refresh worklist, most severe first. It checks record hygiene
only. A flag says what to re-check in the source; it does not say a
co-operative is weak or strong, and the output is not a score or a rating.
NAFSCOB figures are federation-reported, not regulator filings.

```sh
# inline rows (no network at all; the sandbox gets no egress)
python -m financial_evidence.e2b run census --local \
  --param 'records=[{"id":"fake-1","state":"Rajasthan","as_of":"2023-24","loans_outstanding":0,"deposits":10}]' \
  --param reference_date=2026-12-12

# rows fetched from one https URL (that host becomes the job's only egress)
E2B_API_KEY=... python -m financial_evidence.e2b run census --param records_url=https://<host>/<path>.json
```

## Parameters

| Name | Kind | Default | Meaning |
| --- | --- | --- | --- |
| `records_url` | str | none | One plain https URL returning the rows. No credentials, port or fragment. |
| `records` | json | none | The rows inline, 1 to 2,000 objects. Give exactly one of `records_url` or `records`. |
| `state` | str | `Rajasthan` | Rows naming another state are left out and listed in `out_of_scope_ids`. Rows with no state stay in scope and are flagged. |
| `max_age_days` | int | 540 | A row is stale when its as-of date is older than this, counted back from `reference_date`. |
| `reference_date` | str | run date (UTC) | `YYYY-MM-DD`. Fix it for reproducible runs. |

The 540-day default allows for an annual census plus a publication lag. It is
a starting point; the owner sets the real threshold.

## Where the rows come from

LiquiLens serves the NAFSCOB census ids, with each id's geography link
status, through the MCP tool `institution_research_coverage` with scope
`coop_census`. This repo records no REST route for that list, so the job does
not guess one: pass the rows inline, or a URL the owner confirms.

The fetched document may be a list of rows, or an object with the list under
`records`, `rows`, `results`, `items` or `institutions`.

## Fields read from each row

The first present key wins.

| Meaning | Keys |
| --- | --- |
| Census id | `id`, `census_id`, `nafscob_id` |
| Name | `name`, `institution_name`, `bank_name` |
| State | `state`, `state_name` |
| As of | `as_of`, `reference_date`, `period_end`, `financial_year` |
| Loans | `loans_outstanding`, `loans`, `advances`, `loans_and_advances` |
| Deposits | `deposits`, `total_deposits` |
| Geography link | `geography_link`, `geography_link_status`, `geography` (a status string, an object with `status`, or a list of districts), else `district_ids` or `districts` |

As-of values: `YYYY-MM-DD` (a time part is ignored), `YYYY-MM` (read as the
month end), and financial years such as `2023-24`, `2023/2024` or `FY 2023-24`
(read as 31 March of the closing year). A bare year is ambiguous and is
flagged as a missing as-of date rather than guessed. Amounts may be numbers or
numeric strings with commas.

A geography link counts as missing when it is absent, empty, or one of
`missing`, `none`, `null`, `unlinked`, `not_linked`, `unmatched`,
`unavailable`, `pending` or `unknown`. The raw status is kept in the worklist.

## Flags and severity

| Flag | Severity | Meaning |
| --- | --- | --- |
| `duplicate_id` | high | The same id (case and spacing ignored) appears more than once in scope. Every copy is flagged. |
| `missing_id` | high | No census id, or the row is not an object. |
| `zero_loans_with_deposits` | high | Loans are exactly 0 while deposits are above 0. Unusual for a lending co-operative and often an entry gap. |
| `stale` | medium, high past twice the limit | As-of date older than `max_age_days`. |
| `missing_as_of` | medium | No as-of value, or one that cannot be read as a date. |
| `missing_geography_link` | medium | The row cannot be joined to its districts. |
| `missing_state` | low | No state in the row; kept in scope. |
| `missing_amounts` | low | Loans or deposits missing or unreadable, so the zero-loan check could not run. |

Each worklist entry has the row's id, name, row number, overall severity (its
worst flag), the flags with a one-line detail each, the refresh actions, the
as-of date and its basis, age in days, loans, deposits and the geography link
status.

## Ordering

1. Worst severity (high, then medium, then low).
2. Weight of all flags (high 3, medium 2, low 1), largest first.
3. Age in days, oldest first (rows without a date after dated rows of equal weight).
4. Id, then row number.

Entries carry a `rank` from 1. The result also has a summary (records, in
scope, out of scope, flagged, clean, counts by flag and by severity), the
severity rules, and a receipt: the fetch receipt for `records_url`, or a
SHA-256 of the canonical JSON for inline rows.

## Needs the owner

- A confirmed source for the Rajasthan census rows (a URL, or an export to
  pass inline).
- The staleness threshold.
- Whether the field names above match the export; add aliases in
  `census.py` if not.
