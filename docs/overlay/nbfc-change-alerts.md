# NBFC change alerts

Status: draft, research use only. Builds on the customer-side overlay in
[README.md](README.md) and changes none of its contracts.

## Why this exists

The public LiquiLens monitor serves the current value of each NBFC metric, for
example `crar_pct_standalone` for the period ending 2026-09-30. Its own change
block is usually unavailable, with one of two reasons:

- "No comparable reviewed prior reporting period"
- "Metric definition, statement scope or unit changed"

The anonymous tier also withholds monitoring history. So an overlay watchlist
with a `change` rule sees one period per metric and the rule stays `unknown`
until two passes a quarter apart have been kept. In practice quarter on quarter
alerts never fired.

This upgrade adds three things:

1. a shipped preset, `nbfc_quarterly`, with thresholds kept as data;
2. a way to seed the previous quarter from the issuer's own filing, with its
   source receipt, refusing anything that would mix statement scopes or units;
3. a stricter history for change rules, so a missing or non-comparable prior
   period gives `unknown` (insufficient history), never a false alert.

## The preset

File: `src/financial_evidence/overlay/presets/nbfc_quarterly.json`
(schema `liquilens.watchlist-preset.v1`). It holds a complete
`liquilens.watchlist.v1` watchlist plus three blocks:

- `parameters`: each threshold, its default, its allowed range and the rule
  value it sets. A rule value that does not match its parameter default is
  refused when the preset loads, so the numbers live in one place.
- `series`: for each metric id a rule reads, the statement scope and unit it
  must have, and the metric names a seed record may use for it.
- `comparison`: `previous_quarter_end`.

| Rule | Type | Metric | Fires when | Parameter (default) |
|---|---|---|---|---|
| `crar-below-floor` | threshold | `crar_pct_standalone` | CRAR is below the floor | `crar_floor` (15) |
| `lcr-below-floor` | threshold | `lcr_pct_standalone` | LCR is below the floor | `lcr_floor` (100) |
| `crar-qoq-drop` | change | `crar_pct_standalone` | CRAR falls by the parameter or more | `crar_drop_pp` (2 points) |
| `gnpa-qoq-rise` | change | `gnpa_pct_standalone` | GNPA ratio rises by the parameter or more | `gnpa_rise_pp` (0.5 points) |
| `stage3-qoq-rise` | change | `gross_stage3_pct_standalone` | gross Stage 3 ratio rises by the parameter or more | `stage3_rise_pp` (0.5 points) |
| `lcr-qoq-drop` | change | `lcr_pct_standalone` | LCR falls by the parameter or more | `lcr_drop_pp` (25 points) |

The two floors are defaults only. The reviewer confirms the CRAR floor and
whether an LCR requirement applies, and at what level, for each NBFC's
regulatory layer and category. The preset records both floors with
`"source": null` and `"source_status": "needs_source"`: no regulatory citation
has been reviewed for this preset, and it asserts none.

Show the rendered watchlist with any overrides:

```
financial-evidence-overlay preset nbfc_quarterly --param crar_floor=12 --institutions manappuram-finance
```

From Python:

```python
from financial_evidence.overlay.presets import load_preset, render
watchlist, parameters = render("nbfc_quarterly", institutions=["manappuram-finance"], params={"crar_floor": 12})
```

## When two values are compared

A change rule sees two values only when all of these hold:

- the current value is served with status `current` and passed the overlay's
  clock checks;
- the prior value is for the quarter end immediately before the current
  period (2026-06-30 for 2026-09-30, 2025-12-31 for 2026-03-31);
- both share the metric id, statement scope and unit, and those match the
  preset's `series` entry.

Otherwise the rule is `unknown` and the run's `comparisons` block says why:

| Status | Meaning |
|---|---|
| `compared` | both values found and comparable; the rule fired or did not |
| `insufficient_history` | no value for the previous quarter end, the period is not a quarter end, or kept values for that period conflict |
| `not_comparable` | scope or unit differs, or the prior value has none recorded |
| `no_current_value` | the record has no current, clock-valid value for this series |

A value the monitor serves for a period always replaces a seeded value for the
same period, and the run lists it under `superseded_seeds`. A seed never
replaces a served value.

If a served value's unit or scope differs from the preset series, a threshold
alert on it is held back and listed under `suppressed`, because a floor in
percent means nothing against a ratio.

## Seeding the previous quarter

The issuer filings job emits records of this shape. The seeder accepts a list
of them, or an object with a `records` list (other top-level fields are
reported as ignored):

```json
{
  "entity": "manappuram-finance",
  "metric": "crar_pct",
  "period_end": "2026-06-30",
  "value": 0.0,
  "unit": "percent",
  "statement_scope": "standalone",
  "source": {"url": "https://...", "sha256": "<64 hex>", "retrieved_utc": "2026-11-20T09:00:00Z"}
}
```

(The value above is a placeholder, not a figure.)

- `entity`: a canonical id (`inst:in/rbi/...`) or a review slug. Names resolve
  only through an ontology snapshot (`--snapshot`), exactly; ambiguous names are
  refused, never guessed. A record served without an ontology id is matched on
  its review slug.
- `metric`: with `--preset`, any name listed in the series `seed_metric_names`
  (for CRAR: `crar`, `crar_pct`, `crar_pct_standalone`). Without a preset the
  metric id is the name with the scope appended, unless it already ends with it.
- `statement_scope`: `standalone` or `consolidated`.

A record is refused, with a reason, when:

- its statement scope differs from the series, or its metric name names one
  scope and `statement_scope` says another;
- its unit differs from the series, or from the unit already kept for that
  series, or two records for one series carry different units (units are
  never converted; `%` and `pct` are read as `percent`);
- two records give different values for the same period, or local history
  already holds a different seeded value (seeds never overwrite);
- the value is not a finite number, the period is after the run, the source
  was retrieved before the period ended or after the run, the URL is not https,
  or the SHA-256 is not 64 hex characters.

Each seeded value is stored with observation id `seed:<receipt id>` and a
`liquilens.comparative-receipt.v1` receipt holding the entity, metric, period,
value, unit, scope and source (`url`, `sha256`, `retrieved_utc`). The
comparison block of an alert carries that source.

```
financial-evidence-overlay seed --preset nbfc_quarterly --state overlay.sqlite --comparatives comparatives.json [--dry-run]
```

The command exits 1 when any record was refused, and prints every refusal.

Use `run-preset`, not `watch`, on a state file that holds seeds: plain `watch`
does not apply the comparability checks.

## Running

```
financial-evidence-overlay run-preset --preset nbfc_quarterly --state overlay.sqlite \
  [--institutions a,b] [--param crar_floor=12] [--snapshot snapshot.json] \
  [--out out/] [--ephemeral-key-if-missing] [--fail-on-alert]
```

- Receipts are signed with `LIQUILENS_RECEIPT_KEY`. With
  `--ephemeral-key-if-missing` and no key set, the run uses a one-run key and
  says so; those receipts cannot be verified later.
- Webhooks post only when both `LIQUILENS_NBFC_WEBHOOK_URL` and
  `LIQUILENS_WEBHOOK_SECRET` are set (names configurable). Otherwise the run is
  `artifact_only`: nothing is posted and the alerts are written to `--out`.
- The outbox never stores the webhook URL; it is read from the environment at
  delivery time, so a copied state file does not reveal it.
- `--out` holds `summary.json`, `alerts.json`, `report.md` and `receipts/`.

Each alert is a `liquilens.overlay-alert.v1` body, exactly as the overlay
builds it, plus two fields: `preset` (name and effective parameters) and, for
change rules, `comparison` (current and prior values, their origin, and the
seed source when the prior value was seeded).

## Scheduled workflow

`.github/workflows/nbfc-change-alerts.yml` runs every Monday at 03:23 UTC and on
manual dispatch (optional inputs: institutions, CRAR floor). It:

1. runs this page's offline tests;
2. restores the state file from the last successful run's `nbfc-alert-state`
   artifact (read-only `actions: read` permission), so alerts are raised once
   and quarters accumulate;
3. seeds `ops/nbfc-alerts/comparatives.json` when that file exists in the
   repository (it does not yet; see below);
4. runs the preset and writes the report to the job summary;
5. uploads the state (90 days) and the run output (30 days) as artifacts.

Secrets are referenced by name only: `LIQUILENS_RECEIPT_KEY`,
`LIQUILENS_WEBHOOK_SECRET`, `LIQUILENS_NBFC_WEBHOOK_URL`. With none set, the run
still completes: an ephemeral receipt key, no posting, alerts in the artifact.
The workflow writes nothing to the repository and removes nothing. Workflow
inputs reach the scripts only through environment variables.

The state artifact holds public monitor values, seeded comparatives, alert
history and public receipts. It holds no private book and no webhook URL.

## What the monitor served on 2026-12-12

Observed through the public monitor for the preset's default institutions.
This is a snapshot of naming and status, not of values, and it will change.

| Review slug | Series the preset reads, as served |
|---|---|
| `manappuram-finance` | all four ids served, current, for 2026-09-30 |
| `bajaj-finance` | none of the four ids; CRAR served as `crar_standalone`, other ratios as `*_pct` with scope `dossier_reported` or as `*_consolidated` |
| `mahindra-finance` | none of the four ids; CRAR served as `crar_standalone`, other ratios with scope `dossier_reported` |
| `five-star` | `crar_pct_standalone` and `gross_stage3_pct_standalone` only for 2026-03-31 (overdue); the current gross Stage 3 value is served as `gross_stage3_issuer_reported`; no ontology id |
| `ugro-capital` | the CRAR, GNPA and gross Stage 3 standalone ids only for 2025-09-30 (overdue), no LCR; current CRAR served as `crar_standalone`, current Stage 3 as `gross_stage3_ead_standalone`; no ontology id |

So today only Manappuram Finance gets every rule evaluated; for the others the
affected rules stay `unknown`, which the report shows. The same concept served
under different ids from one period to the next is one reason the monitor's own
change block says "Metric definition, statement scope or unit changed". The
preset does not alias ids: deciding that `crar_standalone` and
`crar_pct_standalone` are the same series is a review decision for the monitor,
not something the overlay should assume.

## What this does not do

- No regulatory finding. Floors are defaults pending the reviewer's per-NBFC
  confirmation, and an alert is a prompt for human review.
- No aliasing of differently named metric ids, and no unit conversion.
- No year-on-year or half-yearly comparison; half-yearly reporters stay
  `unknown` for quarter on quarter rules.
- No live data in the tests: every test value is synthetic and labelled so.
