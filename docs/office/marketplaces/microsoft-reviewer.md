# Financial Evidence for Excel: certification notes

Package: [manifest.xml](../excel/manifest.xml). ID:
`acdb8bb2-280d-4c73-aadc-bbd4e1427bf0`, version `1.0.4.0`.
Host: Workbook. Requirement: ExcelApi 1.2. Permission: ReadWriteDocument.
Publisher and manifest ProviderName: LIQUILENS PRIVATE LIMITED.

The task pane is hosted at `https://liquilens.in/office/excel/taskpane`, with
the icons beside it, support at `https://liquilens.in/office/excel/support/`,
privacy at `https://liquilens.in/office/excel/privacy/` and terms at
`https://liquilens.in/financial-evidence/terms/`. Confirm the served bytes match
`docs/office/excel` and `docs/office/office-core.js` before beginning host
acceptance; `sample-record.js` differs on purpose, because the site builds it from
its own sample. No account, sign in, API key, licence key or test credential is
needed; the reviewer needs network access to liquilens.in, agents.seiche.info
and officeapis.public.onecdn.static.microsoft (Microsoft's hosted Office.js). Use
[Microsoft's supported sideload procedure](https://learn.microsoft.com/en-us/office/dev/add-ins/testing/sideload-office-add-ins-for-testing)
for the host under review. A tenant policy can prevent sideloading; that outcome
is an access gate, not a passed or failed runtime test.

## First-use test

1. Open a blank workbook with `Keep my analysis` and `42` in an existing sheet.
2. On Excel's **Home** ribbon, find the **Financial Evidence** group and select
   **Open research review**. Confirm the button has a readable label and tooltip
   and can be reached using the host's keyboard navigation. On a host that does
   not apply the command override, open the installed add-in through its add-in
   menu. Opening the pane must not refresh research, download the sample or insert
   sheets. The host status should say it is connected to Excel. Insertion must
   remain disabled if the host or the declared API requirement is unavailable.
3. Enter `USD,EUR` in **Funding currencies** and `au-sfb,unknown-bank` in
   **Institution watchlist**. Select **Refresh research**.
4. Inspect the visible capture timestamp, row counts and scope. No Financial
   Evidence account, key or purchase is required. Public source values may
   change and can be delayed, partial or unavailable; fixed values are not
   expected. A capture should preserve the source's dates and limitations.
5. Select **Insert new review sheets**. Confirm six new `FE …` sheets appear,
   containing the capture's Funding, Institutions, Gaps, Other data, Status and
   Read me tables. `unknown-bank` must remain explicitly uncovered. Confirm the
   original `Keep my analysis` and `42` cells remain unchanged.
6. Select **Download original evidence** and inspect its original responses,
   selected requests, source clocks and capture time. Save it with the workbook.
   Excel for Mac and iPad cannot save a file from an add-in pane (office-js
   issue 2700), so on those hosts the pane shows a note in place of this button;
   the Status sheet still records every request.
7. Select **Insert new review sheets** again. The add-in must either create a
   distinct new capture group or report a safe collision; it must not overwrite
   existing sheets. Refresh again to obtain new data on a later review.
8. Change an input without refreshing. The previous capture must become
   unavailable for insertion. Try empty inputs, six currencies and malformed
   slugs; errors should be visible. All failed requests must not become a
   successful insertable capture; a partial result must retain failed statuses.
9. Under **Start with a finished sheet**, move the pointer or the arrow keys across
   the drawing; the year and its sentence should follow. Select **Add it to this
   workbook** and confirm that three new sheets appear after the existing ones and
   that `Keep my analysis` and `42` are unchanged. An Excel without ExcelApi 1.13
   shows a link to the download in place of the button.
10. Complete the keyboard, focus, narrow-pane and privacy checks in
   [the common reviewer script](reviewer-tests.md).

## Version 1.0.4.0

Version `1.0.4.0` raises the declared requirement from ExcelApi 1.1 to ExcelApi 1.2,
because inserting the review sets column widths and row heights, which are
ExcelApi 1.2 members. The pane's runtime check now asks for the same set, so
insertion stays disabled on any host without it. Nothing else changed in the
manifest. Its native runs are still to be recorded.

The task pane now loads Office.js from
`https://officeapis.public.onecdn.static.microsoft/1/office.js`, the hosted
location Microsoft's certification report of 11 December 2026 asked for under
policy 1120.1.1. The add-in has no function-file commands, no Microsoft Ajax
dependency and no script-src policy, so nothing else needed to change for it.

## Data and permissions

The task pane sends only entered currencies/slugs to the public research gateway.
It does not send cells, sheet names, Microsoft identity or credentials. The sample
workbook is downloaded from liquilens.in only when its button is selected, with no
selection, cookie or referrer in the request. The ReadWriteDocument permission is
used to check worksheet names for collisions and to create new sheets. It does not
read or update existing cells.
See [the exact Excel privacy policy](https://liquilens.in/office/excel/privacy/).

The publisher's own acceptance copy can add `?operator=1` to both its base
`SourceLocation` and the `Review.TaskpaneUrl` resource so verification calls
from either launch path are labelled synthetic. Keep that test-only manifest separate
from the submitted production manifest. No separate analytics call or learning
enrollment occurs. Do not describe certification tests as independent adoption.

## Recorded acceptance and remaining submission evidence

The [28 October Windows receipt](../excel/native-acceptance-windows-20261028.json)
records version `1.0.1.0` operator-manifest validation and deployment, native
ribbon label/tooltip launch, manual refresh, two six-sheet insertions and all
634 inserted cells checked against the original JSON. The original analysis
markers survived. [Actual host screenshot](assets/native-excel-windows-20261028.png).
The host was Microsoft 365 Apps for business Version 2609, Build 20430.20180.
The deployment was removed after testing. The earlier
[18 October web receipt](../excel/native-acceptance.json) remains separate and
covers version `1.0.0.0`.

On 30 November 2026 a web run of version `1.0.3.0` (Excel for the web in
Chrome on macOS) passed ribbon launch, refresh, two six-sheet insertions, the
evidence download, edit invalidation and both invalid-input messages; the
offline, narrow-pane and removal steps were not run.

Forward Tab, visible focus and Return-to-refresh passed on Windows. Reverse Tab,
full ribbon keyboard traversal, the native all-requests-failed network case,
Mac and mobile are still unqualified. The production manifest's
validation is separate from installation through the test-only operator manifest.
Version `1.0.3.0` changes only the hosting origin, policy links and the preview's
empty-cell label (`(blank)`), plus, from 30 November, the Mac and iPad note in place of
the download; its only native run so far is the 30 November web run. Retest those gates on
1.0.3.0, at least in Excel on the web and Excel on Mac, and record host/build,
release hashes and results before extending supported-host claims. The screenshot is the original 2932×1404
capture; check the active Partner Center form's dimensions before upload.
Use the actual Partner Center account to verify publisher identity and program
enrollment. The source files and this checklist are not account approval or
Microsoft Marketplace acceptance. The copied Power Query route has its own
native execution test and is not the Office.js add-in.

## Institutional positioning and product scope

This listing contains the supported Seiche funding and LiquiLens institution
review workflow. It supports source review and evidence export; it does not
connect private bank systems, read existing workbook cells, grant access to a
vendor subscription, or approve a regulatory decision. RBI asset-quality tools
and the broader product family have separate API/MCP routes in the
[institution product/platform matrix](../../distribution/institution-product-platforms.md).
Do not add unimplemented product commands to this listing or create duplicate
Microsoft submissions to represent those routes. The existing publisher plugins
are separate distribution packages; they do not establish official directory
approval or private institutional controls.

## Verification identity

Generate synthetic verification manifests with `scripts/build_excel_office_addin.py --operator-manifest /path/to/verification.xml`. The generated manifest has its own app ID and verification display name; never reuse the production app identity for an operator URL. Version 1.0.2.0 advanced the production configuration past the earlier shared test identity, and 1.0.3.0 moved hosting to liquilens.in. Historical 1.0.1.0 operator acceptance does not establish native acceptance of 1.0.2.0 or 1.0.3.0.
