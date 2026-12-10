# EIA data for the oil supply and demand model

**Purpose:** Document the EIA inputs, transformation rules, Google Sheets outputs, and intended local Parquet datasets used by the CMR supply-and-demand (S&D) workstream.

**Status:** This note reflects the scripts and design decisions shared through 10 December 2026. The local EIA output directory was most recently agreed as `data/eia/monthly/`; update the scripts to use that location consistently. The S&D calculation that combines these inputs has not yet been built.

## Role in the model

EIA is the current backbone for total-liquids production and demand. Its International data provide individual-country production and several component products. EIA's Short-Term Energy Outlook (STEO) extends production coverage for selected countries, regions, and aggregates, but only for total petroleum and other liquids. STEO PATC series supply total petroleum and other liquids consumption for World, OECD, non-OECD, selected regions, and selected countries.

These series describe total petroleum and other liquids, not crude-only demand. A separate crude balance will require refinery intake as the crude-use proxy. The balance calculation and inventory reconciliation are future steps; the fetchers currently retrieve, prepare, and publish inputs.

## Fetchers and outputs

| Fetcher | Main inputs | Google Sheets tabs | Intended local output |
|---|---|---|---|
| `fetchers/snd/eia/fetch_eia_production.py` (`run_eia_production`) | EIA International monthly CSV and STEO PAPR series | `oil_production_by_country`, `oil_production_aggregate`, `total_oil_production_STEO` | `data/eia/monthly/production.parquet` |
| `fetchers/snd/eia/fetch_eia_demand.py` (`run_eia_demand`) | STEO PATC monthly series | `oil_demand` | `data/eia/monthly/demand.parquet` |
| `fetchers/snd/eia/fetch_eia_inventories.py` (`run_eia_stocks`) | STEO PASC stock series and COSQ_DRAW | `oecd_inventories`, `US_spr` | `data/eia/monthly/commercial_inventories.parquet`; `data/eia/monthly/crude_oil_us_spr_release.parquet` |

The EIA API key is read from `EIA_API_KEY` in the project `.env`. Google Sheets authentication uses `google_service_account.json` from the project root. Keep the service-account key out of Git and do not share its contents.

## Production

### International CSV history

The production fetcher reads `data/petroleum_monthly.csv` (downloadable at https://www.eia.gov/international/data/ file name Petroleum and other liquids - Monthly), lowercases column names, parses `date` values formatted like `01-Jan-2024`, and filters to `activity == production` from January 2024 onward. It drops descriptive/source columns that are not needed for the pivot, then uses country, product, and date to build the country table.

The relevant product series include:

- `crude oil including lease condensate` — crude includes lease condensate and excludes NGLs.
- `NGPL`.
- `other liquids`.
- `crude oil, NGPL, and other liquids`.
- `refinery processing gain`.
- `total petroleum and other liquids`.

International CSV values reported as `MBPD` are relabelled `kbd`; they are **not** multiplied by 1,000. The CSV's latest month for `total petroleum and other liquids` sets the handover point to STEO.

### Country groups in the CSV output

The country tab includes the source country/product observations after dropping countries whose reported product values are zero for every included month. The aggregate tab calculates:

- **OPEC:** sum of the listed OPEC member countries.
- **OPEC+:** sum of OPEC plus the defined extra participants.
- **nonOPEC:** EIA World less OPEC, product by product and month by month.

OPEC+ is shown separately; it is not added to OPEC to make a second world total. The `World` row is retained in the country table as reported by EIA.

### STEO extension and overlap

The STEO production pull starts at the same month as the latest CSV total-oil observation. That overlap is useful for comparing the two sources. The separate STEO tab contains the returned total-liquids values for requested country PAPR series, seven T3B regional series, and direct OPEC/non-OPEC aggregate series. OPEC+ is calculated by summing its selected member-country series; a month is left blank if any member value is missing.

For the combined local production dataset, the intended handover is:

1. Keep International CSV observations through and including its latest month.
2. Append STEO observations beginning with the month **after** the CSV cutoff.
3. Use STEO only for `total petroleum and other liquids`; it does not provide the CSV's full product breakdown.
4. Keep a `source` field so users can distinguish International CSV from STEO observations.

The intended long-form Parquet layout has a `valuedate` index and fields for entity name, product, value, unit (`kbd`), and source. One observation is identified by month, country/group, and product.

**Historical/forecast boundary:** STEO API responses can contain forecast periods. The production script shared in chat requests all periods from the CSV overlap onward and takes the maximum returned period; a final historical-only cutoff still needs to be enforced before this file is treated as a current-only balance input. Do not assume the API's last returned period is historical.

## Demand

The demand fetcher pulls these STEO series in small batches with retries:

- World, OECD, and non-OECD: `PATC_WORLD`, `PATC_OECD`, `PATC_NON_OECD`.
- Seven regions: North America, Central and South America, Europe, Eurasia, Middle East, Africa, and Asia and Oceania.
- Selected country series: Canada, Mexico, United States, Brazil, Russia, China, India, and Japan.

There are 18 named series in the script. `PATC` measures petroleum and other liquids consumption, rather than crude-only consumption. STEO values are converted from million barrels per day to thousand barrels per day by multiplying by 1,000. The Sheet is a wide table with one row per name and one column per month.

The intended local Parquet file is long-format, with `valuedate` as the index and `name`, `series_id`, `product`, `value`, and `uom` columns. `product` is labelled `total petroleum and other liquids`; `uom` is `kbd`.

The shared script used a fixed period range of `2024-01` to `2026-10`. Refresh this range deliberately and exclude forecast observations when a current-only history is required.

## Inventories and SPR

The inventories fetcher pulls:

- `PASC_OECD_T3`: OECD end-period commercial stocks of crude oil and other liquids.
- `PASC_US`: U.S. commercial inventory series.
- `COSQ_DRAW`: U.S. crude-oil stock withdrawals/draws associated with the SPR; this is a flow, not an inventory level.

`PASC_OECD_T3` and `PASC_US` are kept together in `commercial_inventories.parquet`, with `product = total petroleum and other liquids`. `COSQ_DRAW` is kept separately in `crude_oil_us_spr_release.parquet`, with `product = crude oil`. Both use the EIA API's returned units; the script does not normalize these values to another unit. The monthly PASC observations are stock levels, while COSQ_DRAW is a rate/flow series. Preserve its sign as returned and confirm the sign convention before using it in a stock-change formula.

The Google Sheets layouts remain separate: commercial inventory series in `oecd_inventories`, and the SPR series in `US_spr`. These are not a complete world inventory measure: OECD and U.S. commercial stocks do not capture non-OECD stocks or oil in transit.

## Storage convention

All EIA datasets currently discussed are monthly and are intended to live under `data/eia/monthly/`. Future weekly series should go under `data/eia/weekly/`. Keep monthly stock levels, monthly flow rates, and weekly observations distinct; do not add them without matching frequency and sign/unit conventions.

## Current limitations and next steps

1. Confirm that each fetcher writes its local Parquet file under `data/eia/monthly/` and that the stored long-form schema is consistent.
2. Add a historical-versus-forecast filter for STEO series before calling the combined dataset historical/current-only.
3. Compare the overlapping International CSV and STEO production month; retain the source distinction.
4. Build the balance layer: total-oil supply less demand, with processing gain/biofuels handled consistently, then compare with stock changes where coverage permits.
5. Build the crude balance separately using refinery intake as crude use.

No forecast values should enter the current balance unless the model scope is explicitly changed.

## References

- [EIA Short-Term Energy Outlook tables](https://www.eia.gov/outlooks/steo/data.php?type=tables)
- [EIA STEO data browser](https://www.eia.gov/outlooks/steo/data/browser/)
