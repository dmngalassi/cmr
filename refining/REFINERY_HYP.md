# Refinery margin model: assumptions

## 1. Prices

### 1.1 Crude prices

All prices in USD/bbl. Reference: CL (WTI Cushing), front month M1.
Script: `refining/crude_prices.py`. Parameters: `crude_prices` in `config/refining.yaml`.

| Crude | Formula | Source | Type |
|---|---|---|---|
| MEH (WTI Houston) | CL + HOU_CL | Barchart IH1, Argus WTI Houston vs WTI trade month | market |
| MARS | CL + MARS_CL | Barchart JYV, Argus Mars vs WTI trade month | market |
| CLK_HARDISTY (Cold Lake, Alberta) | CL + WCS discount + 0.21 x change in (HSFO - CL) + 0.47 x change in MARS_CL | Alberta monthly WCS, Barchart JMF and JYV | assumed |
| CLK (Cold Lake, US Gulf) | CLK_HARDISTY + 8.8 | as above + pipeline tariff | assumed |

**CLK**
- **WCS as proxy:** Cold Lake was within 0.10 of WCS at Hardisty in four Argus reports (02-2025, 10-2025, 12-2025, 11-2026).
- **WCS discount:** monthly WCS - WTI, Government of Alberta, in `refining/extra_data/wcs_hardisty_monthly.csv`. Copied from price-chart.com, which republishes it; to be replaced with a direct download.
- **Timing:** Alberta's delivery month M is matched with trading month M-1 (October figure = September prices). This is inferred: the regression is only significant this way, and Alberta's October 2026 figure (-17.24) does not match October quotes (-25 to -28).
- **Forward fill:** months not published yet use the last known discount. These rows are marked `filled`.
- **Change** = value of the day minus its average over the month of the WCS discount used. In a published month the average of CLK_HARDISTY - CL equals the Alberta figure.
- **Coefficients** 0.21 (HSFO) and 0.47 (Mars): regression on 106 monthly changes, 2017 to 2026, without 08-2018 to 04-2019. R2 = 0.12, both t = 2.4. They mainly give the daily shape; the level comes from WCS.
- **Pipeline +8.8:** South Bow (Keystone) spot tariff for heavy crude, Hardisty to the US Gulf, from 01-09-2026 (FERC No. 7.44.0). Constant over the history. Observed Gulf - Hardisty gap on five dates in 2025-26: 7.65 to 10.77, average 8.7.

**CLK limits**
- Before 06-2024 rows are marked `low_confidence`: when pipelines are full, the Hardisty discount is wider than quality plus tariff, so CLK at the Gulf comes out too cheap. Worst case: late 2018.
- The forward fill missed the autumn 2026 collapse: 02-11-2026 gives -9.8 at the Gulf vs -22.8 quoted by Argus.
- The discount steps at each month change, so do not use daily CLK changes for volatility or signals.
- Published months use the figure of the same trading month, which was not known on the day. Fine for measuring margins, look-ahead in a backtest.

**Contract month**
- The contract month is the one of CL M1. Diffs and HSFO are matched on `matkey`, not on `mseries`.
- Why: CL expires a few days before the other contracts. In those days CL M1 pairs with their M2.

**Data**
- Source: `data/prices/historical`, daily, from 10-01-2017 (first HSFO price for the CL M1 month) to 18-12-2026 (no daily source after that, IMP-019).
- Missing diff: forward filled with the last value of the same contract month (MEH: 30-11-2018; MARS: 30-11-2018, 02-09-2020, 24-05-2021, 21-06-2023). These rows are marked `filled`.
- Negative WTI on 20-04-2020 (CL = -37.63) is kept as it is. For CLK, HSFO - CL and MARS_CL keep the previous day's value on that day.

### 1.2 Final products

All prices in USD/bbl, except petcoke in USD/t. Every product is priced for the contract month of CL M1, like the crudes.
Script: `refining/final_products.py`. Parameters: `final_products` in `config/refining.yaml`.

| Product | Formula | Source | Type |
|---|---|---|---|
| GASOLINE | EIA spot + RB shape, without the seasonal grade change | EIA USGC conventional regular, Barchart RB | market |
| ULSD | ULSD_USGC | Barchart JLY, Gulf Coast ULSD (Platts) swap | market |
| JET | EIA spot + (ULSD_USGC - EIA ULSD spot) | EIA USGC jet and ULSD, Barchart JLY | assumed |
| LPG | 0.60 x C3_MB + 0.40 x C4_MB | Barchart Mont Belvieu swaps | assumed |
| LSFO | FO1_NYH | Barchart 1% fuel oil New York swap | market |
| HSFO | HSFO_USGC | Barchart USGC HSFO swap | market |
| PETCOKE | 80 USD/t | none | assumed |

**Shape of gasoline (RB)**
- **Why a shape (gasoline and jet):** the EIA spot is a price for the current month, while CL M1 is one or two months ahead. The spot gives the Gulf level, the futures curve moves it to the crude month.
- **CL month = futures M1:** shape = M2 - M1 (one month from the spot).
- **CL month = futures M2** (after CL expiry): shape = M3 - M1 (two months from the spot).
- **How good is it:** tested on ULSD, the only one with a real Gulf swap, 2017 to 2026. EIA + HO shape is on average 1.19 from the swap, against 2.72 with the spot alone. 2022: 2.56. 2026: 4.25. Worst day: 18.1 on 31-10-2022. Expect errors of this kind on gasoline.

**Shape of jet (Gulf ULSD swap)**
- Shape = ULSD_USGC at the CL month - EIA ULSD spot of the same day. It is the same as ULSD swap + regrade of the day (EIA jet - EIA ULSD).
- **Assumption:** the regrade stays the same for the next one or two months. There is no jet curve to check it: NWE jet (JUJ) is on Barchart but empty.
- **Why not swap M1 as the current month:** the swap is a monthly average, so late in the month it lags the spot (average gap 3.8 after the 20th, against 1.7 in the first ten days).

**Gasoline seasonality**
- **Problem:** RB changes grade between March and April (to summer) and between September and October (to winter). The Gulf spot does not change on the same days, so this step must not go into the shape.
- **Fix:** when the shape crosses one of these steps, take out its grade part = that step minus the next clean step. We use the average of the previous 3 years, measured in January-February and July-August.
- **Bridge, about 21 February to 14 March:** CL is on April (summer) but the Gulf still sells winter gasoline. Price = RB April + average (EIA spot - RB April) of 18-31 March in the previous 3 years. Tested error 1.4, against 4.2 without it.
- **Autumn has no bridge:** it was worse in the test (4.1 against 2.8). From about 21 August the October price stays on summer grade until the Gulf spot switches.
- RB history starts in 12-2014, so 2017 uses two years instead of three.

**Other products**
- **LPG:** the 60/40 split comes from the model LPG density (0.540). Mont Belvieu prices, no transport to the refinery.
- **LSFO:** New York, not the Gulf. There is no Gulf low-sulphur fuel oil price in the data.
- **ULSD:** we have the real Gulf swap for the CL month, so it is used instead of EIA + HO shape.
- **ULSD, LPG, LSFO and HSFO** are swaps, read directly at the CL month (`matkey`), so they need no shape.

**Limits**
- In very tight markets the Gulf curve can differ a lot from the futures. Example, 26-10-2026: ULSD with the shape method 193.86 against 185.17 for the real swap.
- The jet - ULSD gap in the model is always the EIA spot regrade of the day.
- When a futures contract is squeezed just before it expires, the shape is distorted (HO, end of April 2022).
- The gasoline price can jump when the bridge starts, because it stops following the spot. Largest case: +16.8 on 23-02-2026, after the Gulf spot had fallen about 12 below RB M1.

**Data**
- Source: `data/eia/spot/raw.parquet` and `data/prices/historical`, daily, from 10-01-2017 to 18-12-2026.
- Missing EIA day (17 days, plus the last 3): EIA - RB M1 and the regrade keep their last value, RB and the ULSD swap move. Gasoline error 0.8 for one day, against 1.8 if the spot itself is held.
- Missing swap: last value of the same contract month. All these rows are marked `filled`.

### 1.3 Intermediates

## 2. Correlations and yields

### 2.1 Correlations

### 2.2 Yields
