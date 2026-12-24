# Financial Evidence for Excel

Refresh source-linked funding and covered-institution evidence, inspect the
capture, and insert six new review sheets without overwriting existing analysis.
The public service needs no Financial Evidence account, API key or payment.

## Get it from Microsoft

The add-in is free in the Microsoft Marketplace: [Financial Evidence by LiquiLens](https://marketplace.microsoft.com/en-us/product/WA200014101).
Microsoft approved and published version 1.0.4.0 on 22 December 2026. In an
organisation, a Microsoft 365 administrator may need to allow it first.

This is an Office.js task-pane add-in, separate from the downloadable XLSX
snapshots and Power Query queries. The source package is available for native
testing and supported sideloading. Microsoft's approval covers the store listing;
runtime acceptance on every compatible Excel host is a separate check. The hosts
tested so far are in the [native acceptance record](../native-acceptance.md).

## Install a development copy

Download [financial-evidence-excel.zip](financial-evidence-excel.zip) and inspect
`SHA256SUMS`. The included `excel/manifest.xml` points to the HTTPS task pane
hosted at `https://liquilens.in/office/excel/taskpane`; the package includes the
corresponding source and shared evidence parser.
It does not run a local server, install a desktop service, or grant permissions.

For Excel on the web, open a workbook, select **Home → Add-ins → More Settings**,
then **Upload My Add-in** and choose `excel/manifest.xml`. The exact navigation
can vary by host or tenant. If upload is unavailable, follow your administrator's
supported deployment policy; the browser desk remains a file-download route.
[Microsoft's web sideload instructions](https://learn.microsoft.com/en-us/office/dev/add-ins/testing/sideload-office-add-ins-for-testing).

For Excel on Mac, use [Microsoft's Mac sideload procedure](https://learn.microsoft.com/en-us/office/dev/add-ins/testing/sideload-an-office-add-in-on-mac).
For production organizational use, follow Microsoft's supported deployment route
for that tenant. Linux users use Excel on the web where their account permits
it, or the existing LibreOffice/browser export route; this package does not
provide a native Linux Excel application.

Manifest version `1.0.1.0` adds **Home → Financial Evidence → Open research review**
on hosts that support add-in commands. The button opens the same task pane; it
does not refresh research or insert sheets. Hosts that do not apply the command
override retain the manifest's task-pane launch location. The 16- and 20-pixel
ribbon icons are renders of the unchanged publisher SVG at
`../marketplaces/assets/icon.svg`.

## Use

Served from liquilens.in, the pane opens with **Start with a finished sheet**: one
bank's public record, drawn small. The drawing comes with the pane, so opening the
pane asks for nothing more. **Add it to this workbook** downloads the finished
workbook from liquilens.in and adds its three sheets after yours. It needs ExcelApi
1.13; an older Excel shows a link to the download instead. The `sample-record.js`
in this folder holds no record, so a pane served from anywhere else leaves the
sample out.

1. Select **Open research review** in the **Financial Evidence** group on Excel's
   **Home** ribbon, or open the installed add-in through the host's add-in menu.
   The task pane should report
   **Connected to Excel** before insertion is available.
2. Enter up to five currency codes and up to five exact institution slugs.
   Defaults are `USD,EUR,INR` and `au-sfb,bajaj-finance`. Leave either field empty
   to skip it. Unknown slugs are explicitly uncovered, not fuzzy replacements.
3. Select **Refresh research**, then inspect capture time, row counts and scope.
4. Select **Insert new review sheets**. Six distinct `FE …` sheets contain
   Read me, Funding, Institutions, Gaps, Other data and Status.
5. Select **Download original evidence** to retain the original JSON responses
   beside your workbook. Review source clocks and gaps before using values.
   Excel for Mac and iPad cannot save a file from an add-in pane, so there the
   pane shows a note in place of this button; use the office desk in a browser.
6. Refresh again when the next review is due. Each insertion uses new sheet
   names. The add-in never edits existing analysis or schedules background work.

Changing an input invalidates the pending capture. Missing/withheld values remain
blank, zero remains numeric zero, and source text is inserted as text. A failed
request remains visible in Status alongside any successful results. If all
requests fail, insertion is disabled. An interrupted insertion can leave partial
new sheets; inspect those sheets before retrying. Nothing is deleted automatically.

Requests are limited to 30 seconds each, three at a time. The insertion adapter
bounds the capture to six sheets, 20,000 cells and a 2 MiB serialized write plan.
For larger captures use the office desk's downloadable files. Funding uses the
existing bounded public workflow; results may be delayed, partial or unavailable.
Funding levels across currencies are not stress rankings and institution states
are evidence-review states, not credit ratings.

## Permissions and data

`ReadWriteDocument` lets the adapter inspect worksheet names to avoid collisions
and create new review sheets. It does not read existing cell values, send workbook
contents, use Microsoft identity, or acquire an access token. Only the selected
currencies and slugs leave the task pane in ordinary public research requests.
The sample download carries no selection, cookie or referrer.
See [privacy](https://liquilens.in/office/excel/privacy/), [service terms](https://liquilens.in/financial-evidence/terms/) and
[support](https://liquilens.in/office/excel/support/).

The manifest targets Workbook with ExcelApi 1.2. A compatible API declaration is
not evidence that all corresponding hosts were tested. See the exact
[reviewer test script](https://beepboop2025.github.io/financial-evidence-skills/office/marketplaces/microsoft-reviewer.md) and
[release states](https://beepboop2025.github.io/financial-evidence-skills/office/marketplaces/status.json). Publisher verification can use a
separate test-only manifest whose task-pane URL ends with `?operator=1` to mark
requests synthetic. Apply that query flag to both the base `SourceLocation`
and the `Review.TaskpaneUrl` resource so fallback and ribbon launches remain
synthetic. Generate the verification copy with
`python3 scripts/build_excel_office_addin.py --operator-manifest /path/to/verification.xml`.
It uses a distinct, stable app ID and a visible verification name, while retaining
production permissions and the current version. Never manually deploy an operator
URL under the production app ID and version: Office can keep resolving that cached
manifest after it is replaced. Version `1.0.2.0` advances the production manifest
past the earlier shared `1.0.1.0` identity. Version `1.0.3.0` moves the task pane,
icons and support page from GitHub Pages to `https://liquilens.in/office/excel/`
and sets `AppDomains` to `https://liquilens.in`. Office caches a manifest by app ID
and version, so the host move needed the version bump. The liquilens.in copy is a
byte-for-byte mirror of this folder's hosted files plus `../office-core.js`, except
`sample-record.js`, which that site builds from its own sample; update both
repositories together. Native acceptance of the new version is
separate from the historical test receipts below. Keep test manifests distinct
from the submitted release. The
[28 October Windows receipt](https://beepboop2025.github.io/financial-evidence-skills/office/excel/native-acceptance-windows-20261028.json) records
`1.0.1.0` ribbon launch, refresh, repeat insertion and 634 inserted-cell checks.
The [earlier web receipt](https://beepboop2025.github.io/financial-evidence-skills/office/excel/native-acceptance.json) covers `1.0.0.0`. Complete
keyboard traversal, native network-failure handling, Mac/mobile and unchanged
production-manifest runtime remain unqualified; marketplace approval is separate.

## Rebuild from the repository

```sh
python3 scripts/build_excel_office_addin.py
python3 scripts/build_excel_office_addin.py --check
```

The archive keeps the `office-core.js` / `excel/` directory relationship needed
by the hosted code. Rehosting requires updating the manifest's HTTPS URLs and
checking the research gateway's allowed-origin policy; merely unpacking the ZIP
does not authorize a new web origin. The gateway's public research reads admit
`https://liquilens.in` (one preflight and one GET from that origin returned a
matching `Access-Control-Allow-Origin` on 29 November 2026). The hosting origin
must also let Office on the web frame `taskpane`: liquilens.in sends a
path-scoped `Content-Security-Policy: frame-ancestors` for that page only. The MIT licence covers client code, not
unrestricted redistribution of every upstream source.
