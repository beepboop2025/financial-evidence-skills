# Trustee coverage from issuers' own filings

The `issuer_filings` sandbox job reads key ratios from an NBFC's own results
filing and turns them into dated, receipted records that can seed a watchlist
history. It is part of the E2B job set described in [README.md](README.md).

## The gap it addresses

- **HDB Financial Services** shows only its RBI NBFC register entry in
  LiquiLens: ontology id `inst:in/rbi/hdb-financial-services-limited`,
  CIN `U65993GJ2007PLC051028`, LEI `335800WLGF5TDN2DEO63`. There are no ratio
  figures behind that entry yet.
- **SBFC Finance** and **Northern Arc Capital** need their consolidated
  figures refreshed.

Debt-listed NBFCs disclose key ratios with their results under SEBI LODR
Regulation 52(4), for example capital adequacy, gross and net NPA or Stage 3,
and liquidity coverage. These disclosures usually show the current period and
a prior comparative period, which is also what NBFC change alerts need.

## What this job does and does not do

It does:

1. Fetch each filing URL that a person supplied, inside a fresh E2B sandbox
   that can reach only those hosts (plus PyPI when a PDF needs `pypdf`).
2. Extract plain text: `pypdf` (an exact pin, installed only when a filing is
   declared as a PDF) for PDFs, a tag stripper for HTML.
3. Pull ratio rows with `parse_ratio_disclosure` and turn them into records
   with `to_comparatives`. Every record carries the filing URL, the SHA-256 of
   the bytes read and the retrieval time, and is marked
   `review_status: unreviewed`.

It does not:

- Find filings. **The owner or a reviewer supplies the filing URLs.** The
  manifest keeps `source_url` null with status `needs_source` until then.
- Write anything to LiquiLens. **Full coverage still needs backend ingestion
  in the private API repo**: the records this job emits are a reviewed input
  for that ingestion, not a published LiquiLens record. Until that lands, HDB
  stays register-only on api.liquilens.in.
- Fill a missing figure, guess a fiscal calendar, or choose between two
  readings of a line. Those cases are reported, not resolved.

## The manifest

`src/financial_evidence/e2b/data/issuer_manifest.json` ships inside the
package. It lists:

| slug | name | CIN / LEI | statement scope | source |
| --- | --- | --- | --- | --- |
| `hdb-financial-services` | HDB Financial Services Limited | as above (supplied by the owner) | standalone (default choice, to confirm against the filing) | `null`, `needs_source` |
| `sbfc-finance` | SBFC Finance Limited | `null` (not supplied) | consolidated | `null`, `needs_source` |
| `northern-arc-capital` | Northern Arc Capital Limited | `null` (not supplied) | consolidated | `null`, `needs_source` |

No URL, CIN or LEI in the manifest was filled from memory. A test fails if a
URL appears in it.

## Running it

Read the exact program first, then run it. Use the real filing URL that the
owner or a reviewer supplied in place of the placeholder below.

```sh
python -m financial_evidence.e2b show issuer_filings \
  --param 'filings=[{"entity": "hdb-financial-services", "url": "https://...", "scope": "standalone"}]'

E2B_API_KEY=... python -m financial_evidence.e2b run issuer_filings \
  --param 'filings=[{"entity": "sbfc-finance", "url": "https://...", "scope": "consolidated"}]' --out sbfc.json
```

Each filing takes:

| key | required | meaning |
| --- | --- | --- |
| `entity` | yes | a plain slug; manifest slugs also attach the name, CIN and LEI |
| `url` | yes | `https` only, default port, no user name or password |
| `scope` | for slugs not in the manifest | `standalone` or `consolidated` |
| `format` | when the URL path does not end in `.pdf` or `.html` | `pdf` or `html` |
| `period_hint` | no | column labels when the text has no header row: `{"current": "2026-09-30", "prior": "2026-03-31"}` or a list of labels |

At most 12 filings per run. Hosts are taken from the supplied URLs; nothing
else is reachable from the sandbox.

## What the parser reads

| metric id | example labels |
| --- | --- |
| `crar_pct` | Capital to risk-weighted assets ratio (CRAR), Capital adequacy ratio |
| `gnpa_pct` | Gross NPA ratio, GNPA |
| `nnpa_pct` | Net NPA ratio, NNPA |
| `gross_stage3_pct` | Gross Stage 3 assets (%), Gross Stage III, GS3 |
| `net_stage3_pct` | Net Stage 3 assets (%), Net Stage III, NS3 |
| `lcr_pct` | Liquidity coverage ratio, LCR |
| `pcr_pct` | Provision coverage ratio, PCR |

Values are read from the end of each line: `19.50%`, `19.50`, `1,234.56`,
`(0.20)` for a negative, and `-`, `NA` or `Nil` for a missing value (`Nil` is
not read as zero; the line is reported so a reviewer decides). Tier I and
Tier II capital lines are not total CRAR and are ignored. Stage 3 and NPA are
kept as different metrics because filings label them separately and the two
figures need not match; a label that names both is reported, not merged.

LCR is read as a percent. It is converted from a multiple only when the line
clearly says so (`times`, `(x)` or `1.45x`). A bare LCR value below 10 with no
unit is reported as `lcr_unit_ambiguous` rather than guessed.

**Columns.** When a header row of dates or periods sits above a line (for
example `Particulars 30.09.2026 31.03.2026`), each value takes that column's
label, and `period_end` is set when the label is a calendar date (numeric
dates are read day first, as Indian filings write them). Fiscal
labels such as `Q2 FY27` are kept as labels and are not turned into dates.
Change or variance columns are dropped. With no header, one value is
`current` and two values are `current` then `prior`; `period_hint` can name
them instead.

**Scope headings.** A short heading line that says Standalone or Consolidated
marks the rows under it. `to_comparatives` leaves out rows marked with the
other scope, so a filing that carries both tables yields only the declared one.

### What goes to `unparsed`

A line that names a tracked ratio but cannot be read without guessing is kept
in `unparsed` with its line number, the raw line and a reason:

| reason | meaning |
| --- | --- |
| `stage3_gross_or_net_unclear`, `npa_gross_or_net_unclear` | the label does not say gross or net |
| `multiple_metrics` | the label names two metrics, for example "Gross Stage 3 / Gross NPA" |
| `amount_not_ratio`, `mixed_units` | the line is in rupees or mixes units |
| `times_unit_on_pct_metric`, `lcr_unit_ambiguous` | a multiple where a percent is expected, or an unmarked LCR multiple |
| `value_out_of_pct_range`, `negative_ratio` | a value that cannot be that ratio; the whole line is held back |
| `missing_value` | a column shows `-` or `NA`; the other columns are still read |
| `too_many_values_without_header`, `column_count_mismatch` | values do not line up with known columns |
| `values_not_in_columns` | prose that mentions figures, for example "improved to 2.1% from 1.9%" |

Lines that do not name a tracked ratio (debt-equity, net worth and so on) are
ignored.

## Output

The run envelope's `result` holds one entry per filing (status, receipt, text
SHA-256, rows, unparsed lines, headers found) and a flat `comparatives` list:

```json
{
  "entity": "example-nbfc",
  "metric": "gross_stage3_pct",
  "period_end": "2026-09-30",
  "period_label": "30.09.2026",
  "value": 12.34,
  "unit": "pct",
  "statement_scope": "standalone",
  "source": {"url": "...", "sha256": "...", "retrieved_utc": "..."},
  "line_number": 42,
  "review_status": "unreviewed",
  "basis": "issuer results filing, key ratios (SEBI LODR Regulation 52(4)), parsed text"
}
```

(The entity and values above are made up to show the shape; they are not
any issuer's figures.) Repeats of
the same figure collapse to one record. Two different values for the same
metric and period are both kept and marked `conflict: true`. A filing that
cannot be read is `unavailable` with the error type, never an empty answer;
a filing read cleanly with no ratio lines is `no_ratio_rows`.

## Known limits

- Scanned PDFs (images with no text layer) yield no text. OCR is not part of
  this job.
- PDFs encrypted with AES need the `cryptography` package, which is not
  installed; such a filing comes back `unavailable` with `DependencyError`.
- Some exchange and company sites refuse scripted reads. The job reports the
  HTTP status; it does not retry through another route.
- The parser works on text lines, not table geometry. A layout that splits
  one table row over several lines may land in `unparsed`; a reviewer then
  reads that line from the filing.
- Every record needs a person to check it against the filing before it is
  ingested.
