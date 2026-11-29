# Seiche connector for Power Platform: owner steps

Status on 29 Nov 2026: built and checked offline. Nothing has been imported, submitted or opened as a pull
request. Partner Center work (the offer, the package upload, the certification report and the Go live sign off)
belongs to a separate owner session; this file only prepares it.

## What is here

| File | Use |
| --- | --- |
| `connector.json` | The source. Edit this, then run the generator. |
| `connector/apiDefinition.swagger.json` | OpenAPI 2.0 definition: 10 read-only operations on `api.seiche.info`, anonymous. |
| `connector/apiProperties.json` | Brand colour `#0b0f16`, publisher and stack owner LIQUILENS PRIVATE LIMITED, no connection parameters, no policy templates. |
| `connector/icon.png` | 230 x 230 PNG: the Seiche wave on its own dark tile, square, opaque, mark at 63 percent of the width. |
| `connector/intro.md` | The documentation file Partner Center packages require (Microsoft's certified readme template). |
| `connector/readme.md` | The same text under the name the PowerPlatformConnectors repository uses. |
| `live-shapes.json` | Value-free shapes (field names and JSON types) of 10 live responses read on 29 Nov 2026, 12:37 to 12:40 UTC. |
| `service-openapi-facts.json` | Paths, parameters and unavailable flags from Seiche's own OpenAPI 3.1 document (0.16.18). |

Operations: List official rate series, Get the dated history of a rate series, Compare overnight funding
conditions across markets, List defined rate spreads, Get India funding and liquidity evidence, List countries
with funding references (it also fills the country picker), Get funding references for a country, Get GIFT City
funding and FX context, Get world markets context, Get the global money market atlas. Routes the spec marks
"Unavailable: source reuse rights under review", the POST gold carry route, `/undertow/*`, `/api/trade-safety/*`
and the legacy gauge, tide and as-of routes are left out, and the tests keep them out.

## Owner decisions before submission

1. **Shared caller address limit.** Seiche 0.16.18 (`backend/seiche/api.py`, `MARKET_SERIES_RATE_LIMIT_PER_MIN = 30`)
   allows 30 market data reads a minute per caller address on the rates, India, country and GIFT City routes and
   answers 429 with `Retry-After: 60`. Connector calls leave from Microsoft's shared outbound addresses (the
   AzureConnectors service tag), so every user of the connector in a region shares that budget. Options: keep
   it (intro.md already warns users), or give those address ranges their own budget in Seiche. Microsoft's
   checklist asks for at least 10 successful calls per operation during testing, so spread the test calls out.
2. **Privacy link.** The connector uses the company page `https://liquilens.in/privacy/` (it covers Seiche).
   Seiche's own `https://seiche.info/privacy` exists but was marked "operational draft pending legal review" on
   29 Nov 2026. Use one link in both `connector.json` and Partner Center.
3. **Contact address.** `info.contact` carries `mrinal@liquilens.in`, which becomes public when the files are
   open sourced. A role address can replace it in `connector.json`.
4. **Categories.** `Finance;Data` in the definition; choose the same two in Partner Center (it allows three).
5. **Legal terms.** Partner Center offers the Microsoft Standard Contract or your own terms link.

## Steps

1. **Environment.** Use a Power Platform environment with Dataverse. A developer environment is enough (the
   Power Apps Developer Plan is free).
2. **Sign in with the CLI.** Install the Power Platform CLI, then `pac auth create --environment <environment URL>`.
3. **Solution.** In the maker portal, Solutions, New solution, for example `SeicheConnector`, with a publisher
   for LIQUILENS PRIVATE LIMITED.
4. **Import the connector into that solution:**

   ```
   pac connector create \
     --api-definition-file integrations/power-platform/seiche/connector/apiDefinition.swagger.json \
     --api-properties-file integrations/power-platform/seiche/connector/apiProperties.json \
     --icon-file integrations/power-platform/seiche/connector/icon.png \
     --solution-unique-name SeicheConnector
   ```

5. **Test every operation.** Custom connectors, Seiche, Test: create a connection (it asks for nothing), then
   run each operation until it has at least 10 successful calls and no runtime or schema validation errors:

   | Operation | Test input |
   | --- | --- |
   | List official rate series | none |
   | Get the dated history of a rate series | Series ID `US.TREASURY.PAR_YIELD_10Y`, Days `30` |
   | Compare overnight funding conditions across markets | none, then Markets `US-USD,EA-EUR` |
   | List defined rate spreads | none |
   | Get India funding and liquidity evidence | none |
   | List countries with funding references | none |
   | Get funding references for a country | Country Code `JP` (picked from the list) |
   | Get GIFT City funding and FX context | none |
   | Get world markets context | Section `summary`, then `forex` and `all` |
   | Get the global money market atlas | none (a large response) |

   The two fields that `live-shapes.json` could not confirm (the world markets sections other than the summary,
   and the item type of an empty country gap list) are listed under `unsampled` in `connector.json`; check them
   in these runs.
6. **Solution Checker.** Run it on the connector solution and clear every finding.
7. **Export** the connector solution.
8. **Flow solution.** Create a second solution with a flow that uses the connector, for example Recurrence,
   then Compare overnight funding conditions across markets, then Apply to each over Markets. Export it.
   Microsoft's package validator expects this solution to contain the connector and the workflow.
9. **Package Deployer package:** `pac package init --outputDirectory SeichePackage`, then from that folder
   `pac package add-solution --path <ConnectorSolution.zip>` and `pac package add-solution --path <FlowSolution.zip>`,
   then `dotnet publish`, which writes `bin/Debug/SeichePackage.1.0.0.pdpkg.zip`.
10. **Final zip.** Put exactly two files at its root: `connector/intro.md` and the `.pdpkg.zip`. Check it with
    Microsoft's `scripts/ConnectorPackageValidator.ps1` from the PowerPlatformConnectors repository:
    `pwsh ConnectorPackageValidator.ps1 <absolute path to the zip> n` (on macOS set `$env:TEMP = $env:TMPDIR`
    in PowerShell first, because the script writes to `$env:TEMP`).
11. **SAS link.** Upload the zip to Azure Blob Storage and create a SAS URL that stays valid for at least 15 days.
12. **Partner Center (separate owner session).** Marketplace offers, Microsoft 365 and Copilot program, New offer,
    **Connectors & Agents in Microsoft Copilot Studio**. Packages: the SAS URI; leave the OAuth client fields
    empty (the connector is anonymous). Properties: the categories, the legal terms, the privacy link and the
    support link `https://liquilens.in/support/`. Availability: no HideKey (a HideKey also stops Microsoft
    generating the connector's documentation). Then Review and publish. The seller account must be verified,
    enrolled in the Microsoft 365 and Copilot program and registered in the commercial marketplace program
    (policy 5000.1.1.25), and the Entra ID account needs an email address or the request is auto-rejected.
13. **What Microsoft reviews.** Within about 48 hours the Product overview tab shows a certification report:
    package structure (policy 5000.1), icon, title and description (5000.2.1 to 5000.2.3), response schemas and
    the definition (5000.2.4 and 5000.2.6), website, support address and privacy link (5000.3.1), HTTPS with
    TLS 1.2 or later (5000.3.1.6), and the Responsible AI and inappropriate content rules for agent-ready
    connectors. After it passes, a preview environment (the Store Link under Publisher sign off) stays open for
    two business days: build new flows, test every operation, then select Go live. Microsoft then deploys the
    connector in the Premium tier to every region; its pages give 10 to 14 days on the verified publisher page,
    7 to 10 business days in the FAQ and 5 to 6 weeks on the testing page.
14. **Open source.** Certified connector files live in `microsoft/PowerPlatformConnectors` under
    `certified-connectors/Seiche/` (`apiDefinition.swagger.json`, `apiProperties.json`, `readme.md`, optionally
    `icon.png`), through a pull request to `dev` labelled `certified-connector`. The owner reads that diff and
    opens the pull request.

## Checks you can run here

- `python3 scripts/build_power_platform_connectors.py --check` (generated files current)
- `python3 -m unittest tests.test_power_platform_connectors` (the offline certification rules)

The tests check: OpenAPI 2.0 structure and Microsoft's connector vocabulary, unique PascalCase operation ids,
summaries of 80 characters or fewer with only letters, digits, spaces and parentheses and no trailing
punctuation, descriptions as full sentences, `x-ms-summary` and `x-ms-visibility` on every operation and input,
encoding on path inputs, bounded text inputs, one exact 200 schema per operation and no other schema, arrays
with items, no unsupported keywords, schema counts and depth, the title (30 characters, no reserved words) and
description (31 to 499 characters, no product names or links), the connector metadata, apiProperties, the icon
(PNG, square, 100 to 230 pixels, under 1 MB, opaque, border equal to the brand colour, mark under 70 percent),
the file names, the readme template headings, the lab's claim rules, the tool text hygiene that directory
scanners grade, every input against Seiche's own OpenAPI facts, and every declared response field against the
live shapes.

## Not checkable offline

Title and icon uniqueness among certified connectors; grammar and spelling review; Microsoft's own swagger
validator, Solution Checker and package validator (they need an environment and the solution package); the 10
successful calls per operation and schema validation in the Test tab; the Responsible AI review; acceptance of the
privacy, support and legal links; uptime (99.9 percent is recommended).

## Refreshing the recorded evidence

Each refresh reads `api.seiche.info`, whose anonymous use is metered per caller address and shared by every
session on one machine, so refresh deliberately (the 29 Nov capture used 10 calls, one per operation):

- OpenAPI facts: save `https://api.seiche.info/api/openapi.json` to a file, then
  `python3 scripts/build_power_platform_connectors.py --spec-from <file> --read-at <date>`.
- Live shapes: save one response per operation as `<folder>/<operationId>.json`, using each operation's `sample`
  request from `connector.json`, then `python3 scripts/build_power_platform_connectors.py --shapes-from <folder> --read-at <time>`.
- Icon: `python3 scripts/build_power_platform_connectors.py --render-icon` (needs Pillow).

## Sources (all read 29 Nov 2026)

- Get your connector certified, overview (ms.date 30 Jun 2026): https://learn.microsoft.com/en-us/connectors/custom-connectors/submit-certification
- Prepare Copilot Studio and Power Platform connector files for certification (ms.date 28 Sep 2026): https://learn.microsoft.com/en-us/connectors/custom-connectors/certification-submission
- Verified publisher certification process (ms.date 30 Jun 2026): https://learn.microsoft.com/en-us/connectors/custom-connectors/submit-for-certification
- Fix Swagger Validator errors (ms.date 16 Jul 2024, updated 7 May 2025): https://learn.microsoft.com/en-us/connectors/custom-connectors/certification-swagger-validator-rules
- Fix certification policy errors (ms.date 20 Feb 2026): https://learn.microsoft.com/en-us/connectors/custom-connectors/certification-policy-errors
- Connector string guidance (ms.date 13 Mar 2025): https://learn.microsoft.com/en-us/connectors/custom-connectors/connector-string-guidance
- Create a custom connector with an OpenAPI extension (ms.date 3 Jun 2026): https://learn.microsoft.com/en-us/connectors/custom-connectors/openapi-extensions
- Test your connector in certification (ms.date 20 Feb 2026): https://learn.microsoft.com/en-us/connectors/custom-connectors/certification-testing
- Custom connector FAQ (ms.date 30 Oct 2026): https://learn.microsoft.com/en-us/connectors/custom-connectors/faq
- Power Platform CLI connector commands (ms.date 25 Oct 2026): https://learn.microsoft.com/en-us/power-platform/developer/cli/reference/connector
- Create packages for the Package Deployer tool (ms.date 29 Oct 2026): https://learn.microsoft.com/en-us/power-platform/alm/package-deployer-tool
- PowerPlatformConnectors repository (README, `templates/certified-connectors/readme.md`, `schemas/`, `scripts/ConnectorPackageValidator.ps1`, dev branch): https://github.com/microsoft/PowerPlatformConnectors
