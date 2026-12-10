# JODI data for the oil supply and demand model

**Purpose:** Document the JODI-Oil fetchers, their definitions, outputs, and how these datasets are intended to support the CMR S&D model.

**Status:** This note reflects the JODI fetcher designs and latest modifications discussed through 10 December 2026. JODI production Parquet outputs are implemented in the checked-in fetcher. The local JODI inventories Parquet output has been discussed and patched in the working version; confirm it is present in the active repository copy before relying on it.

## Role in the model

JODI is a country-level source for primary oil production and closing stocks, subject to country reporting coverage. The production data can help fill gaps in country-level EIA coverage, but JODI production has not yet been merged into the EIA production history or used in a calculated global balance. JODI closing stocks provide country-level context and possible non-OECD coverage; their country coverage is incomplete and should not be treated as a complete world total.

JODI fetchers retrieve observations and write local Parquet files. The JODI production fetcher does not write to Google Sheets. The JODI closing-stocks fetcher writes the `jodi_inventories` tab and is intended to save a local Parquet dataset as well.

## Configuration and credentials

`jodi.yaml` maps JODI product and flow codes to descriptions and maps country codes to country names. Product and flow codes use the JODI REST API v1.2 definitions. The fetchers read `JODI_EMAIL` and `JODI_PASSWORD` from the project `.env` or process environment. Do not store these credentials in YAML or commit them.

## JODI production and other sources

Fetcher: `fetchers/snd/jodi/fetch_jodi_production.py`  
Runner: `run_jodi_production()`

The fetcher queries the JODI primary table in `KBD` for two flows:

- `INDPROD`: Production.
- `OSOURCES`: From other sources, including inputs of additives, biofuels, and other hydrocarbons produced from non-oil sources.

It requests up to a 36-month lookback and saves the latest 12 available months. For each flow, it creates a country-by-month Parquet table for each product:

| Product code | File stem | Meaning |
|---|---|---|
| `CRUDEOIL` | `crude_oil.parquet` | Crude oil including lease condensate; excludes NGL. |
| `NGL` | `ngl.parquet` | Natural gas liquids recovered from gas separation and processing. |
| `OTHERCRUDE` | `other.parquet` | Other primary oil, including refinery feedstocks, additives/oxygenates, and other hydrocarbons. |
| `TOTCRUDE` | `total.parquet` | Total primary oil. |

Expected file structure:

```text
data/jodi/
├── production/
│   ├── crude_oil.parquet
│   ├── ngl.parquet
│   ├── other.parquet
│   └── total.parquet
└── other_sources/
    ├── crude_oil.parquet
    ├── ngl.parquet
    ├── other.parquet
    └── total.parquet
```

Each file is wide: `country_name` is the row index and available months are columns. Missing country/month observations remain null; they are not converted to zero. The unit is `KBD` as requested from the API, although the wide table does not include a separate unit column. This fetcher is a source dataset only; it is not currently used in the EIA/STE0 balance assembly.

## Closing stocks

Fetcher: `fetchers/snd/jodi/fetch_jodi_inventories.py`  
Runner: `run_jodi_closing_stocks()`

The closing-stocks pull uses:

- Table: primary.
- Flow: `CLOSTLV` (closing stock level).
- Unit: `KBBL` (thousand barrels).
- Start month: January 2024.
- End month: the previous completed month at run time; JODI reporting may lag that query date.
- Products: `CRUDEOIL` and `TOTCRUDE`.

The Sheet output is `jodi_inventories`, with one country/product row and month columns. The fetcher also appends OECD and non-OECD sums, based on a configured OECD country-code list; non-OECD is the set of JODI-reporting countries outside that list, not an estimate for every non-OECD country.

### Stock scope and product labels

JODI closing stocks are primary stocks within national territory, including stocks held by importers, refiners, stock-holding organizations, and governments. JODI does not provide an ownership split in this flow, so the data do not separate commercial stocks from government/strategic stocks. They are not automatically identical in coverage to EIA commercial stocks or to a dedicated SPR series. [JODI closing-stock definition](https://www.jodidata.org/oil/support/faqs.aspx)

The local Parquet product labels are intended to be:

- `crude oil` for `CRUDEOIL`.
- `total oil` for `TOTCRUDE`.

The intended local file is `data/jodi/total_inventories.parquet`, in long format with `valuedate` as the index and `name`, `product`, `value`, and `unit` columns. It should contain country rows plus the OECD/non-OECD aggregate rows, in `kbbl`.

### Total-versus-crude data adjustment

Before creating country tables or aggregates, the current logic replaces a country's `TOTCRUDE` closing-stock value with its `CRUDEOIL` value when the total is missing, zero, or lower than crude. This enforces `total oil >= crude oil` for each country/month, but it is a model-side data adjustment—not a JODI-reported value. The run reports how many country/month values were adjusted. Retain this distinction when interpreting or auditing the Parquet output.

## Using JODI with the wider balance

1. Keep JODI production and EIA/STE0 production separate at source level.
2. Compare coverage by country and month before using JODI to fill EIA gaps.
3. Do not add JODI aggregates to EIA world/regional totals if that would double-count the same countries.
4. Use JODI closing stocks as a separately identified stock reference. Avoid adding JODI and EIA inventories without aligning geography, stock scope, and reporting months.
5. Derive stock changes from month-end closing levels as current month closing stock minus prior month closing stock. JODI's definition is closing minus opening; a positive change means build and a negative change means draw. [JODI notes on stock data](https://www.jodidata.org/news/notes-on-stocks-data)

## Current limitations and next steps

- Reporting gaps vary by country, product, flow, and month; missing must remain distinct from zero.
- JODI's latest completed month query can extend beyond the latest reported month. Use actual returned observations when setting the data cutoff.
- Validate country-name/code mapping and product balance coverage before aggregation.
- Confirm the local inventories Parquet output is present in the active script and that its caller unpacks all returned values from `prepare_sheet_values()`.
- Integrate JODI production only after country/month coverage, overlap, and source precedence rules have been defined.
- Avoid describing JODI closing stocks as commercial-only or as a separately reported SPR series.

## References

- [JODI Oil Manual and manuals page](https://www.jodidata.org/capacity-building/jodi-manuals.aspx)
- [JODI Oil database: available data and flow definitions](https://www.jodidata.org/oil/support/jodi-oil-manual.aspx)
- [JODI notes on stocks data](https://www.jodidata.org/news/notes-on-stocks-data)
