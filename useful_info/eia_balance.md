# EIA Weekly U.S. Oil Balance

## Purpose and scope

This fetcher collects weekly U.S. national petroleum-balance data from EIA's Weekly Petroleum Status Report (WPSR), Table 1, *U.S. Petroleum Balance Sheet*. It supports a weekly crude-oil balance and a weekly total-products balance. It does not build PADD or other subregional balances.

The fetcher retrieves the latest 260 distinct weekly observations (about five years) from EIA's current workbook:

- Workbook: https://ir.eia.gov/wpsr/psw01.2.xlsx
- Runner: [fetch_eia_weekly_balance.py](../fetchers/snd/eia/fetch_eia_weekly_balance.py)
- Series configuration: [eia.yaml](../config/eia.yaml)

## How the fetcher works

Running `run_eia_weekly_balance()`:

1. Locates the project root by searching upward for `config/eia.yaml`.
2. Reads the `weekly_data` entries and the Google spreadsheet ID from that config.
3. Downloads the current WPSR workbook to a temporary file.
4. Extracts series from the workbook's `Data 2` sheet using the exact EIA source key (series ID). This avoids confusing similarly named series such as product imports and product exports. Series absent from `Data 2` use the workbook's label-based fallback.
5. Selects the latest 260 distinct dates available across the configured series.
6. Writes local Parquet files and refreshes the `crude` and `total_products` tabs in the configured Google Sheet.

The Google Sheet writer clears and rewrites those two tabs. Other tabs in the spreadsheet are left alone. If either target tab does not exist, the runner creates it.

## Local output

Files are written under `data/eia/weekly/`. Each Parquet file has `valuedate` as its index and includes `name`, `series_id`, `value`, and the product/transfer metadata from the YAML configuration.

| File | Configured observations |
| --- | --- |
| `production.parquet` | Crude production, NGL production, renewable/oxygenate production, processing gain |
| `flows.parquet` | Crude imports and exports; total-products imports and exports |
| `refinery_runs.parquet` | Crude refiner net input |
| `transfers.parquet` | Transfer to crude supply |
| `adjustments.parquet` | Crude adjustment and total petroleum adjustment excluding crude |
| `stock_change.parquet` | Crude SPR stock change, crude stock change excluding SPR, total-products stock change |
| `product_supplied.parquet` | Total petroleum products supplied |

Values are retained as reported by EIA. The source series are in thousand barrels per day (kb/d); stock-change series in this workbook are reported as weekly-average rates, also in kb/d.

## Google Sheet layout

The configured spreadsheet receives two wide tables:

- `crude`: series relevant to the crude balance
- `total_products`: series relevant to the products balance

Each tab has `name`, `series_id`, and one column per observation date, formatted `dd-mm-yyyy`. The tabs are rebuilt from the config on each run. Balance-specific signs from `balance_signs` are applied in the sheet output; the local Parquet keeps EIA's original signs.

## Configured series

The series list lives in `config/eia.yaml`. Current entries include:

### Crude balance

- Field production+�u���T `WCRFPUS2`
- Crude imports"��y��y� `WCRIMUS2`
- Crude exports �w^~)�t `WCREXUS2`
- SPR crude stock change+�u���T `WCSSCUS2`
- Commercial crude stock change (excluding SPR) �w^~)�t `WCESCUS2`
- Unaccounted-for crude / adjustment+�u���T `WCRAUUS2`
- Refiner net input of crude+�u���T `WCRRIUS2`
- Transfer to crude supply �w^~)�t `W_EPC0_TVP_NUS_MBBLD`

### Total-products balance

- NGL production+�u���T `W_EPL0_YPG_NUS_MBBLD`
- Net production of oxygenates and renewable fuels �w^~)�t `W_EPOOXR_YPT_NUS_MBBLD`
- Refinery and blender processing gain �w^~)�t `WPGNPUS2`
- Product imports"��y��y� `WRPIMUS2`
- Product exports+�u���T `WRPEXUS2`
- Total-products stock change �w^~)�t `WPESCUS2`
- Total petroleum adjustment excluding crude"��y��y� `W_EPP0_VUA_NUS_MBBLD`
- Petroleum products supplied+�u���T `WRPUPUS2`

Crude refinery input and transfer-to-crude are also included in the products tab because they are useful when reconciling across the crude/products boundary.

## Balance checks and sign conventions

Use stock changes as the reconciliation target. A positive stock change means a build; a negative stock change means a draw. EIA's SPR stock-change series follows that convention too, so a draw is negative in the raw series. When expressing an SPR draw as a supply flow in a commercial-crude balance, subtract the raw SPR stock change.

### Crude

The implied commercial crude stock change is:

```text
crude production
+ crude imports
- crude exports
+ transfer to crude supply
- crude refinery input
- raw SPR stock change
+ crude adjustment
```

This can be compared with EIA's crude stock change excluding SPR (`WCESCUS2`). For example, a negative SPR stock change (withdrawal) becomes a positive supply contribution after the subtraction.

### Total products

For a products stock-change reconciliation, use EIA's net refinery/blender production of products excluding NGPL, renewable fuels/oxygenates, and processing gain, then add those three components back:

```text
net refinery/blender product production excluding NGPL, renewables, and gain
+ NGL production
+ renewable/oxygenate production
+ processing gain
+ product imports
- product exports
- transfer to crude supply
- petroleum products supplied
+ total petroleum adjustment excluding crude
= implied total-products stock change
```

Compare the result with EIA's total-products stock-change series (`WPESCUS2`). Keep the transfer sign consistent: a transfer into crude supply is a deduction from products supply.

### Current products-balance coverage gap

The current `config/eia.yaml` does not yet include the net refinery/blender production series needed above:

- EIA series: `W_EPP1_YPT_NUS_MBBLD`
- Description: Weekly U.S. Refiner and Blender Net Production of Petroleum Products less Natural Gas Plant Liquids, Renewable Fuels/Oxygenate Plant, and Refinery Processing Gain

Until this series is added to the config and fetched, crude refinery input (`WCRRIUS2`) must not be treated as a substitute for net product output in a products stock-change reconciliation. The current products inputs are useful for analysis, but they are not yet a complete production-side reconstruction of the EIA products balance.

## Maintenance notes

- Add, remove, or reclassify fetched series in `config/eia.yaml`; the runner uses the `dataset` field to choose the local Parquet file and `balances` to choose the Google Sheet tab.
- Keep EIA's original series IDs in the config. Extraction from `Data 2` depends on matching these exact source keys.
- The runner uses the newest dates in the current workbook. EIA revisions to historical observations will be reflected the next time the runner is executed.
