# Double-read every image-read figure (`doubleread` job)

Some urban co-operative banks publish their capital and deposit figures only as
scanned images. LiquiLens read those figures with one OCR engine, tesseract
5.5.2, run twice on the same 300 dpi crop (page segmentation modes 6 and 7).
The `doubleread` job re-reads each such figure with engines from different
families, checks it against its peer group and any regulatory floor the
reviewer supplies, and marks it `publish` only when two independent readers
agree and no flag is open. Everything else is `hold_for_review`, with the
reasons attached.

A held figure is unconfirmed. It is not shown to be wrong.

## Why two runs of one engine are one source

Two tesseract runs share the same model, the same training data and the same
weaknesses. A smudged 8 that tesseract reads as 3 in one mode will usually be
read as 3 in the other mode too, so their agreement says little about the
scan. The job therefore groups readings by engine family:

| Family | Counts as | Examples of readings in the family |
| --- | --- | --- |
| `tesseract` | one source | psm 6, psm 7, and this job's own grayscale, Otsu threshold and 3x upscale run |
| `azure_docintel` | one source | Azure AI Document Intelligence `prebuilt-read` or `prebuilt-layout` |
| `human` | one source | a person reading the scan, recorded with their name |

The job's own tesseract run uses different preprocessing, so it can expose a
tesseract misread (a disagreement inside the family holds the figure), but it
can never confirm a tesseract reading. Only a second family or a named person
can. An engine name the job does not recognise holds the figure rather than
counting as a new source.

## The rules

1. `normalise_reading(text)` turns OCR text into one number or nothing. It
   accepts `3.54 %`, `3,54`, `15.56%`, `(2.10)` and a minus sign. Inside a
   token that already has a real digit, `O` or `o` reads as 0 and `l` or `I`
   as 1. It returns nothing for two numbers, digits mixed with other letters,
   a leading decimal point (possibly a dropped digit) or `1,234` (a thousand
   or a decimal comma).
2. `compare_readings(primary, secondary, tolerance_abs=0.05)` returns `agree`,
   `disagree`, `single_source` (one side has no number) or `no_reading`
   (neither has one), with both values and the difference.
3. `plausibility(metric, value, peers, floor, supervisory_action)` returns flags:
   - `below_regulatory_floor`: below the floor the caller passed. No floor is
     ever assumed.
   - `implausible_vs_peers`: below peer p25 by more than half the
     interquartile range, or below p25 when no p75 is given, and no
     supervisory action is on record that could explain it.
   - `out_of_range`: below 0 or above 100 for a share-of-a-whole percentage
     (CRAR, CET1, Tier 1, CASA, GNPA, NNPA, PCR). LCR, NSFR and the
     credit-deposit ratio are not tested this way because they can exceed 100.
4. `decide(readings, flags)` publishes only when two or more families each
   have a number, every pair agrees within the tolerance, no family disagrees
   with itself, and no flag is open. A flag closes only with a clearance that
   names its reviewer (`cleared_flags`), and the clearance is kept in the
   output.

Only low values are tested against peers. A high GNPA reading, for example, is
not flagged by this job.

### Floors are the reviewer's, with their source

The minimum CRAR for an urban co-operative bank depends on its tier and on the
RBI framework in force for the period. The module ships a table,
`DEFAULT_FLOORS`, with one entry for CRAR whose value is `null`, status
`needs_source` and `reviewer_must_confirm: true`. It documents the parameter;
it supplies no number. To test a floor, pass it per run with its source:

```json
"floors": {"crar_pct": {"value": <floor>, "source": "<RBI circular and paragraph>", "confirmed_by": "<reviewer>"}}
```

A floor without a `source` is refused before any code is built.

### Tolerance

The default tolerance is 0.05 percentage points. That lets `15.56` and
`15.565` agree, but it also lets `3.54` and `3.58` agree, and OCR errors are
often one wrong digit. For publication a reviewer may prefer
`tolerance_abs=0.005` or `0`; every output records the tolerance used and the
difference found.

## Running it

```sh
python -m financial_evidence.e2b show doubleread --param 'items=[{"bank": "Example UCB", "metric": "crar_pct", "image_url": "https://images.example.org/disclosure.png", "crop": [120, 840, 260, 880], "prior_readings": [{"engine": "tesseract", "engine_version": "5.5.2", "config": "psm 6", "text": "15.56"}], "peers": {"n": 22, "p25": 14.38, "median": 15.565}}]'
python -m financial_evidence.e2b run doubleread --param 'items=[...]' --param engines=tesseract,azure_docintel --param azure_endpoint_host=<your-resource>.cognitiveservices.azure.com --local
```

Replace the example URL with the bank's own disclosure image. The job never
hard-codes a bank URL; it declares as hosts exactly the image hosts in the
parameters plus the Azure endpoint host when that engine is on. Each item can
carry `bank`, `metric`, `image_url`, `crop` (`[left, top, right, bottom]` in
pixels), `prior_readings`, `peers`, `floor`, `supervisory_action`,
`cleared_flags`, `note` and `period_end`. Top-level `peers` and `floors` map a
metric to its values and fill items that carry none. At most 50 figures per
run. Images must be PNG, JPEG or TIFF; a PDF page has to be rendered to an
image first.

Each figure in the result carries the image receipt (URL, SHA-256, bytes,
time), the crop, the prior readings marked `caller_supplied`, every engine run
with its version, settings, raw text and the SHA-256 of the exact image it
read, the peers and floor used (marked `caller_supplied`), the flags, the
decision, `candidate_value`, `value` (set only when published) and the
reasons.

## Engines

### tesseract (on by default)

Needs the `tesseract` binary on the machine that runs the job. Pillow is used
for the crop, grayscale, Otsu threshold and 3x upscale when it is installed;
without Pillow an uncropped image is read as is and a crop is reported as
`unavailable`. If the E2B template has no tesseract, the run reports
`engine_not_run:tesseract:unavailable` and the figure stays held; it does not
fail.

### Azure AI Document Intelligence (off by default)

The job calls the REST API (`prebuilt-read` by default, or `prebuilt-layout`,
API version `2024-11-30`) with the standard library only. To switch it on:

1. The owner creates a Document Intelligence resource in the Azure portal
   (credits from the Azure startup programme) and copies its endpoint and one
   key.
2. Set them in the environment of the machine that runs the job, never in a
   file in this repository:
   ```sh
   export AZURE_DOCINTEL_ENDPOINT=https://<your-resource>.cognitiveservices.azure.com/
   export AZURE_DOCINTEL_KEY=...
   ```
3. Run with `--param engines=tesseract,azure_docintel` and
   `--param azure_endpoint_host=<your-resource>.cognitiveservices.azure.com`
   so the host is declared.

The key travels only in the request header to the declared endpoint host. If
Azure answers with an operation URL on any other host, the job stops and does
not send the key there. The key never appears in the job code, its parameters,
the envelope or an error.

Today the core runner does not pass environment variables into an E2B
sandbox, so inside a sandbox Azure reports `not_configured`. Use `--local`
for Azure runs until the core runner gains a way to pass the two variables.
Confirm the API version and the response shape on the first live run.

## Apna Sahakari Bank: CRAR 3.54% stays held

Apna Sahakari Bank's CRAR was read as 3.54% by tesseract only (two runs, one
source). Its peer group (n=22) has CRAR p25 14.38 and median 15.565, so 3.54
is below p25 and is flagged `implausible_vs_peers`. Its only enforcement
record is a 2021 penalty of Rs 79 lakh, which is not a supervisory action that
would explain a capital shortfall, so the flag is not silenced. The decision
is `hold_for_review` with reasons `single_source` and
`flag:implausible_vs_peers`.

We do not say the figure is wrong. It stays held until either:

- a second engine (Azure) reads the same number and a named reviewer, having
  looked at the scan and the bank's other disclosures, clears the peer flag in
  writing; or
- a person reads the scan, is recorded as a `human` reading with their name,
  and clears the peer flag with a note.

Its CASA figure, 42.79, was also read only by tesseract. It raises no flag
but is held as `single_source` until a second engine or a person confirms it.

The same applies to the other banks with image-read figures: Mehsana Urban,
Nutan Nagarik and Surat People's. Their figures have not been run through this
job yet, so their status is unknown until they are.

## Status

Built and tested offline with fake engine outputs, fake fetches and a fake
Azure service. No live tesseract, Azure or E2B run has been made. Open items
for the owner: an E2B template with tesseract installed, the Azure resource
and its two environment variables, a way to pass those variables into a
sandbox, and a sourced CRAR floor for each tier if the floor check is wanted.
