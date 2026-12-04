# CMR Repository Structure

This repository is a local energy-market data and analysis project. It contains two related workstreams:

1. **Price data and market analytics** for WTI, Brent, ULSD/heating oil, and RBOB futures.
2. **Supply and demand (S&D)** data, including JODI oil production, with a broader oil-balance dashboard planned.

The repository is being built as an offline-first Python project. Streamlit is the intended interface once the data and calculation pipeline are established.

## Repository layout

```text
.
├── analytics/                    # Derived price analytics, including rolling volatility and VaR
│   └── var_vol.py
├── calculators/                  # Price transformations and calculations
│   ├── time_spreads.py
│   └── roll_adjust.py
├── config/                       # YAML configuration for products and calculations
│   ├── analytics.yaml
│   ├── expiry.yaml
│   ├── futures.yaml
│   └── timespreads.yaml
├── country_groups/               # Country group definitions used by S&D analysis
│   └── eia.yaml
├── data/
│   └── tickers/                   # Local ticker data; normally excluded from Git
│       └── <ticker>/px/
│           ├── fixed/              # Standardized, unadjusted prices and spreads
│           ├── radj/               # Roll-adjusted prices and spreads
│           ├── vol/                # Rolling volatility outputs
│           └── var/                # Rolling historical VaR outputs
├── fetchers/
│   ├── prices/
│   │   └── fetch_finzdata.py       # Fetches and incrementally appends futures bars
│   └── snd/
│       └── jodi/
│           └── fetch_jodi_production.py
├── standardizers/
│   └── stdize_finzdata.py           # Converts raw futures rows to standard datasets
├── runners/
│   └── run_prices_pipeline.py       # Runs the price pipeline in dependency order
├── .env                            # Local secrets, never commit
├── .env.example                    # Example environment-variable names
├── fetch_jodi_api.py               # JODI API retrieval workflow
├── pull_jodi_api.py                # JODI API pull/processing workflow
├── jodi.yaml                       # JODI data configuration
├── requirements.txt                # Python dependencies
└── Global_Oil_Balance_Build_Plan.docx
```

Some folders and files above describe the price-pipeline structure established during development; the repository may not yet contain every listed module in every checkout. The expiry calendar belongs in `config/expiry.yaml` for the roll-adjustment runner.

## Price data pipeline

The price pipeline processes the energy futures roots `CL` (WTI), `B` (ICE Brent), `HO` (heating oil/ULSD), and `RB` (RBOB). Its runner calls each stage in order:

1. **Fetch** current contract data from FinzData and append rows not already present in each raw file.
2. **Standardize** raw bars into the common dataset columns.
3. **Calculate time spreads** from the fixed outright curve.
4. **Roll-adjust** the outright and configured spread series.
5. **Calculate rolling volatility and historical VaR** from the configured source layer.

The main runner is `run_prices_pipeline.py`. Each stage exposes a runner function so the full sequence can be called from one place.

### Price data layout

Each ticker stores its price datasets under `data/tickers/<ticker>/px/`:

```text
data/tickers/CL/px/
├── fixed/
│   ├── raw.parquet
│   ├── outright.parquet
│   ├── oi.parquet
│   ├── volume.parquet
│   ├── ts12.parquet
│   ├── ts26.parquet
│   ├── tsJJ.parquet
│   └── tsDD.parquet
├── radj/
│   ├── outright.parquet
│   ├── ts12.parquet
│   └── ts26.parquet
├── vol/
│   ├── outright.parquet
│   ├── ts12.parquet
│   └── ts26.parquet
└── var/
    ├── outright.parquet
    ├── ts12.parquet
    └── ts26.parquet
```

The raw file preserves the provider's response. Standardized price and spread files use:

```text
valuedate, asof, type, matkey, mseries, value, uom
```

`matkey` is the contract maturity in `MMYYYY` format. `mseries` is the curve position (1, 2, 3, ...). On a roll-adjusted series, `matkey` identifies the actual incoming contract from its roll date onward; historical values before a roll are adjusted while retaining the maturity that supplied each original observation.

The raw futures feed currently provides a recent rolling history window. The fetcher therefore compares each response with the saved raw data and appends new observations rather than replacing older locally accumulated rows.

### Price configuration

- `futures.yaml` maps exchange month codes to calendar months and defines roots and units of measure.
- `config/expiry.yaml` maps ticker roots and `MMYYYY` maturities to last trade dates; the roll calculator uses this to schedule rolls.
- `timespreads.yaml` defines which calendar and curve spreads to calculate for each root.
- `analytics.yaml` selects a source layer, roots, and datasets for each analytic metric.

The current roll rule is to roll three weekdays before the maturity's listed last trade date. Weekdays are Monday through Friday; exchange holidays are not currently handled. If a scheduled roll date lacks both prices, the calculator searches backward for the latest earlier date with an outgoing/incoming price pair and reports the fallback.

The current rolling analytics use a 10-observation window and 95% one-day historical VaR. Volatility is the unannualized standard deviation of daily absolute price changes. VaR is the positive loss corresponding to the 5th percentile of those changes. A full 10-change window requires 11 price observations. These settings can be changed in the analytics script as history grows.

## Supply and demand (S&D)

The S&D workstream currently includes JODI API retrieval and configuration. The broader objective is to combine supply, demand, and stock data into an oil-balance view, organized by country and country groups, and eventually present the analysis in the Streamlit dashboard.

- `fetchers/snd/jodi/` contains source-specific JODI fetchers.
- `jodi.yaml` holds JODI-specific configuration.
- `country_groups/eia.yaml` stores country group definitions for analysis and aggregation.
- `Global_Oil_Balance_Build_Plan.docx` records the planned oil-balance build.

Keep provider retrieval, source-specific cleaning, and downstream balance calculations separate. This allows additional S&D providers to be added without coupling their formats to the analysis layer.

## Local setup and secrets

Create and use a Python virtual environment for this repository, install dependencies from `requirements.txt`, and select that environment as the VS Code interpreter/kernel. API credentials belong in the local `.env` file and should never be committed. `.env.example` documents the required variable names without containing secrets.

## Git and generated data

Parquet outputs and local secrets are runtime assets. Keep `.env` out of Git, and commit source code, configuration, and documentation rather than generated market-data files unless there is a specific reason to version a small fixture.
