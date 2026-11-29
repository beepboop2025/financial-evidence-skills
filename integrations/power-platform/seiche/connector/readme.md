# Seiche

Seiche is a free public research service from LIQUILENS PRIVATE LIMITED that publishes source-dated funding, money market and reference FX evidence from official publishers. This connector reads Seiche's public research data: official rate series and their histories, overnight funding conditions beside policy rates, defined rate spreads, India and country funding references, GIFT City context, and world money market summaries, each with its source, observation date and freshness status.

## Publisher: LIQUILENS PRIVATE LIMITED

## Prerequisites

- No Seiche account, key or payment is needed. Seiche is free and stays free.
- Microsoft offers connectors from external publishers as Premium connectors, so you need a plan that includes Premium connectors.

## Supported Operations

### List official rate series

Lists the official rate series that Seiche stores, grouped by market. Each series carries its identifier, unit, cadence, latest value and observation date, publication and capture times, freshness status, publisher and source page. The series identifiers are accepted by the rate series history operation.

- No inputs.

### Get the dated history of a rate series

Returns one official rate series with its latest observation, source, separate clocks and freshness status, followed by its dated observations for the requested number of calendar days. Missing dates are not filled, and percentiles describe past values only.

- **Series ID** (required): The Seiche identifier of an official rate series, such as US.TREASURY.PAR_YIELD_10Y, as returned in the rate series list.
- **Days** (optional): The number of calendar days of history to return, counted back from the latest stored observation, from 1 to 20000. The service default is 400.

### Compare overnight funding conditions across markets

Returns each market's overnight benchmark beside its policy anchor, floor and ceiling, with the spread to the policy anchor, the position inside the policy corridor and the reason for any unavailable value. Levels in different currencies are shown side by side and never ranked.

- **Markets** (optional): Comma separated market identifiers, such as US-USD,EA-EUR, up to 20 markets. When it is empty, the default set of overnight funding markets is returned.
- **Window Days** (optional): The calendar window in days for own-history percentiles, from 250 to 7300. The service default is 1095.

### List defined rate spreads

Returns each defined government curve slope and issuer spread with its latest value in basis points and where that value sits in its own history inside the stated window. The own-history percentile describes past values only and is not a forecast.

- **Window Days** (optional): The calendar window in days for own-history percentiles, from 250 to 7300. The service default is 1095.

### Get India funding and liquidity evidence

Returns dated Reserve Bank of India policy, money market, liquidity and government securities evidence, with the benchmark yield curve, curve spreads, a net liquidity summary, coverage counts and the series that are restricted or unavailable. Restricted or unavailable series are listed by name and never reported as zero.

- No inputs.

### List countries with funding references

Returns the countries that have public funding references, with each country code, name and market identifier. The country codes are accepted by the country funding operation.

- No inputs.

### Get funding references for a country

Returns dated policy, money market, liquidity and government bond references for one country, with coverage counts, government curves, known gaps, caveats and sources. Missing or restricted evidence is reported as a gap, never as zero.

- **Country Code** (required): The two letter code of a country with funding references, such as JP or DE.

### Get GIFT City funding and FX context

Returns dated overnight funding rows for the Indian rupee, the US dollar and the UAE dirham, reference FX rows from the European Central Bank and the Central Bank of the UAE, and weekly gold futures positioning. Reference FX rates are reference rates, not executable quotes.

- No inputs.

### Get world markets context

Returns a bounded projection of money market, FX, capital market and China macro context, with its clocks, citation, coverage and evidence boundaries. One section or all sections can be returned; chart histories are never included, and coverage is curated and partial.

- **Section** (required): The section to return: the summary, one domain, the China macro catalog, the source registry, the methodology or all sections.

### Get the global money market atlas

Returns every registered money market at its native publication frequency, with the overnight benchmark, policy anchor, policy relative spread, coverage counts and known gaps for each market. The response is large because it includes observation histories.

- No inputs.

## Obtaining Credentials

None. Seiche is an anonymous, read-only service, so the connection asks for no sign-in and no key.

## Getting Started

1. Create a connection. It needs no inputs.
2. Add **Compare overnight funding conditions across markets** to a flow that runs on a schedule, then loop over **Markets** to record each market's overnight benchmark, policy anchor, spread and observation date in a table.
3. Add **Get the dated history of a rate series** with Series ID `US.TREASURY.PAR_YIELD_10Y` and Days `90` to chart a series. The rate series list gives every identifier.
4. Read **Status**, **Freshness** and **Observation Date** before you use a value. An empty value means the evidence is unavailable, not zero.

## Known Issues and Limitations

- Seiche is research, not investment advice. It executes nothing and reads no private records.
- Legacy forecasts, stress scores, backtests and replays are unavailable pending source qualification. This connector does not offer them.
- Restricted or unavailable evidence is returned as restricted or unavailable, with an empty value or a named gap. It is never zero, calm or healthy.
- Reference FX rates are reference rates, not executable quotes.
- Percentiles and other own-history statistics describe past values only. They are not forecasts.
- Raw rate levels in different currencies are shown side by side and never ranked.
- Coverage is curated and partial. Some series are restricted by their publishers' reuse terms and appear only as named gaps.
- Seiche limits market data requests per caller address and answers `429 Too Many Requests` with a `Retry-After` header. Requests from this connector leave from shared Microsoft addresses, so frequent flows can be throttled; space them out.
- The global money market atlas response is large because it includes observation histories. The funding conditions operation gives a lighter side by side view.
- The designer lists the main fields of each response. Other fields in a response can be read with the Parse JSON action.
- The rate series history returns each observation as a pair of the date and the value. Inside an Apply to each loop, read them with the expressions `item()[0]` and `item()[1]`.

## Frequently Asked Questions

### Does Seiche cost anything?

No. Seiche is free and stays free. Microsoft's licensing for Premium connectors still applies to the connector itself.

### Where do the numbers come from?

From official publishers such as central banks, treasuries and statistics agencies. Each value carries its source, source page, observation date, publication time when known, and the reuse status recorded for the source.

### Why is a value empty?

Because the source is restricted, unavailable or not yet published, or because the inputs of a calculation share no observation date. An empty value means the evidence is unavailable; it is never zero. A stale value keeps its number and is marked STALE.

### Can this connector trade or move money?

No. Every operation is a read-only research request.

## Deployment Instructions

1. Install the Power Platform CLI and sign in to your environment with `pac auth create --environment <environment URL>`.
2. Run `pac connector create --api-definition-file apiDefinition.swagger.json --api-properties-file apiProperties.json --icon-file icon.png --solution-unique-name <your solution>` from this folder.
3. Or, in the maker portal, open **Custom connectors**, choose **New custom connector** and **Import an OpenAPI file**, select `apiDefinition.swagger.json`, then upload `icon.png` and set the background colour to `#0b0f16` on the **General** tab.
4. Create a connection. It needs no inputs, because the service is anonymous.

## Resources

- Website: https://seiche.info/
- Developer guide: https://seiche.info/developers
- Support: https://liquilens.in/support/
- Privacy: https://liquilens.in/privacy/
