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
- GASOLINE and ULSD include the US RIN cost (see 1.3). GASOLINE is the finished 87 octane grade, worth a bit more than the CBOB most US refiners sell.

**Data**
- Source: `data/eia/spot/raw.parquet` and `data/prices/historical`, daily, from 10-01-2017 to 18-12-2026.
- Missing EIA day (17 days, plus the last 3): EIA - RB M1 and the regrade keep their last value, RB and the ULSD swap move. Gasoline error 0.8 for one day, against 1.8 if the spot itself is held.
- Missing swap: last value of the same contract month. All these rows are marked `filled`.

### 1.3 Intermediates

For the contract month of CL M1, like crudes and final products. USD/bbl, except NAPHTHA in USD/t.
Scripts: `refining/rin_cost.py`, then `refining/intermediates.py`. Parameters: `rin_cost` and `intermediates` in `config/refining.yaml`.

**Rule:** a market price when there is one. If not, work back from the product the stream becomes.

| Stream | Formula | Changes the refinery margin? | Type |
|---|---|---|---|
| LSR (light naphtha) | C5_MB, Mont Belvieu natural gasoline | yes, sold by CDU only | market |
| NAPHTHA (heavy, coker, treated, hydrocracker, wild) | NAP_NWE, no freight | yes, heavy sold by CDU only, wild sold | assumed |
| KERO (untreated) | JET - treating cost | yes, sold by CDU only | assumed |
| GASOIL (high sulphur) | ULSD - RIN cost - treating cost | yes, sold by CDU only | assumed |
| AR_LS (atm residue, S below 0.5 %: WTI) | 0.79 x VGO + 0.21 x VR_LS | yes, sold by CDU only and hydroskimming | assumed |
| AR_HS (atm residue, S above 0.5 %: Mars, Cold Lake) | HSFO | yes, same | assumed |
| VR_LS (vacuum residue, WTI) | (LSFO - 0.10 x GASOIL) / 0.90 | yes, sold by complex | assumed |
| VR_HS (vacuum residue, Mars, Cold Lake) | (HSFO - 0.25 x GASOIL) / 0.75 | yes, sold by complex | assumed |
| VGO | 0.70 x GASOLINE + 0.30 x ULSD - RIN cost | no | assumed |
| COKER_GASOIL | VGO - treating cost | no | assumed |
| LCO | GASOIL | no | assumed |
| FCC_C4 | IC4_MB, Mont Belvieu isobutane | no | assumed |

Streams marked "no" are always processed in the current configurations: their price only splits the margin between units. Hydrogen and fuel gas keep their Henry Hub formulas.

**RIN cost**
- Whoever makes gasoline or diesel for the US must hand in RINs. The cost is inside the US price of gasoline and ULSD (futures, swaps and EIA spot), so the refinery receives it and pays it out again.
- **Cost per gallon** = cellulosic % x D3 + BBD % x D4 + (advanced - BBD - cellulosic) % x min(D4, D5) + (total - advanced) % x D6. Prices: EPA trades, 5-day average. Percentages: EPA, 40 CFR 80.1405.
- **Selling gasoline or ULSD:** keep the full price, take the RIN off later in the margin (net margin after RIN).
- **Pricing another stream from gasoline or ULSD:** take the RIN off the price.
- Jet, naphtha, LPG and fuel oil have no RIN obligation.
- **Size:** 1.2 USD/bbl in 2019, 7.8 in 2023, 11.6 in 2026.
- **Blending is not modelled:** the refinery buys all its RINs. A refiner with blending racks is between the margin before and after RIN. Exports pay no RIN but sell at a lower price, so they are ignored.

**Treating cost**
- Hydrogen + energy + chemicals of the hydrotreater (KHT for kero, DHT for gasoil), from `margin_model`. It depends only on Henry Hub and fixed numbers, never on product prices, so there is no loop.
- About 0.4 USD/bbl for kero and 1.5 for gasoil. No fixed cost and no profit for the buyer, so it is a minimum discount.

**Checks against published Gulf prices** (USD/bbl, Argus 14-02-2025 unless noted)

| | Ours | Published |
|---|---|---|
| RIN cost | 4.6 | 5.3 |
| GASOIL | 91.1 | 92.4 (heating oil) to 94.0 (1,200 ppm diesel) |
| LCO | 91.1 | 91.5 (2 % S) to 93.6 (0.5 % S) |
| VGO | 87.4 | 89.7 |
| AR_LS | 83.9 | about 85 to 87 (Brent + 10 to 12) |
| RIN cost, 10-06-2021 | 7.1 | 9.8 (Platts) |

**Limits**
- **RIN cost is on the low side**, mostly when RINs move fast: EPA trade prices follow the market with a delay (June 2021: D6 at 1.48 against a market near 1.97). It also uses the final percentages of each year, which for 2020 to 2022 were set after the fact.
- **NAPHTHA:** NWE is not the Gulf. On four dates in 2021 to 2025 NWE was on average 21 USD/t above Gulf heavy naphtha, with single days from -12 to +77. No freight correction: TC14 rates and flat rates are not in the data.
- **LSR:** three published Gulf quotes were within 1.3 USD/bbl of natural gasoline.
- **VGO and AR_LS are too high in very tight markets:** about 10 to 12 for VGO in April 2026, compared with Argus.
- **AR_HS:** too high for Cold Lake, whose residue is heavier and more sulphurous than HSFO.
- **VR:** the 10 % and 25 % of gasoil needed to thin it are assumptions. To be replaced with viscosity from the assays.
- **FCC_C4:** butylenes are usually worth more than isobutane.

**Data**
- Daily, 10-01-2017 to 18-12-2026. The last EPA RIN price is 27-11-2026; later days keep the last RIN cost.
- Rows using a forward filled input are marked `filled`.

## 2. Correlations and yields

### 2.1 Correlations

**Reformer (REF)** - agreed, NOT coded yet: the model still uses 84 + 0.25 x (N+2A - 68.3) for reformate and 3.0 + 0.04 x (N+2A - 68.3) for H2, N+2A in weight %.

- **N+2A** = naphthenes + 2 x aromatics of the heavy naphtha (reformer feed). High = more reformate, less gas.
- **Reformate, vol %** = 142.7914 - 0.77033 x RON + 0.219122 x (N+2A), with N+2A in **volume %**. Source: Fahim, Fundamentals of Petroleum Refining, table 5.3, read from a second-hand copy; to be checked on the book.
- **Units:** the assays give N and A in weight %. Converted with typical densities: paraffins 0.700, naphthenes 0.775, aromatics 0.870. Yield goes back to weight % with reformate density 0.795 and the feed density of each crude.
- **RON (our choice):** 96 for normal and max diesel, 100 for max gasoline. More RON = less reformate.
- **H2:** to be decided. The book formula has to be verified first; until then the old rule stays.
- **Gas and LPG:** what is left, split as in the base yields.

| Reformate, weight % | Old | New, RON 96 | New, RON 100 |
|---|---|---|---|
| WTI Light | 84.0 | 88.5 | 85.2 |
| Mars | 77.8 | 84.1 | 80.8 |
| Cold Lake | 83.4 | 86.9 | 83.6 |

- **Check:** a semi-regenerative plant reports 81 to 86 weight % at RON 93 to 97, so the formula is a bit optimistic.
- **Limit:** reformate is priced as 87 octane gasoline, without the premium for its higher octane.

**Hydrogen consumption** - agreed, NOT coded yet: the model still uses fixed values (DHT 1.0, HC 2.5, KHT 0.15 weight % of feed).

| Unit | Rule, H2 in weight % of feed | WTI | Mars | Cold Lake |
|---|---|---|---|---|
| DHT, gasoil | scf/bbl = 110.7 x S% + 10.2 x (% sulphur removed) - 659, down to 15 ppm | 0.63 | 0.89 | 0.98 |
| DHT, LCO | 1.3 fixed (about 800 scf/bbl, mostly aromatics) | 1.3 | 1.3 | 1.3 |
| HC | 2.5 + 0.19 x S% of the VGO | 2.5 | 2.9 | 3.2 |
| KHT | 0.15 fixed (mild treatment) | 0.15 | 0.15 | 0.15 |

- **DHT gasoil** is an empirical correlation (Maples, from the Colorado School of Mines course CBEN409), not stoichiometry. Conversion: 1 scf of H2 = 0.00241 kg.
- **HC:** only the sulphur part is stoichiometric: 3 H2 per S atom removed = 0.19 weight % of H2 per 1 % of sulphur.
- **Excess H2:** the reactors run with much more H2 than they consume, but the excess is recycled. The model only counts what is consumed.
- **Limit:** H2 lost in purges and dissolved in the products is not added separately.
- **Effect:** less than 0.10 USD/bbl of crude for each correction.

**Coker** - no change, already in the code. Gary & Handwerk, weight % of feed, CCR of the vacuum residue:

- Coke = 1.6 x CCR | gas = 7.8 + 0.144 x CCR | naphtha = 11.29 + 0.343 x CCR | gasoil = the rest.
- **Check:** on six residues with CCR 14.6 to 25.5 (delayed coking review, data of 1982) the coke formula is off by about 2 points on average.
- **Modern cokers** at low pressure make less coke, about 1.45 x CCR in one example. We keep 1.6 (our choice), so Mars and Cold Lake margins are on the low side.
- **Limits:** WTI (CCR 2.4) is far below the range of the data, so its coker yields are not reliable. Cold Lake (28.7) is slightly above it.

### 2.2 Yields
