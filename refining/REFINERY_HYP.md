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
| SLURRY_LS (VGO sulphur below 0.5 %: WTI) | LSFO | yes, sold | assumed |
| SLURRY_HS (Mars, Cold Lake) | HSFO | yes, sold | assumed |
| UCO (unconverted oil of the hydrocracker) | VGO | yes, sold | assumed |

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

### 1.4 Octane value of the gasoline components

Scripts: `refining/octane.py` (value of one point), then `refining/price_deck.py`. Parameters: `octane_value` and `price_deck` in `config/refining.yaml`.

**Rule:** price of the component = GASOLINE + (AKI - 87) x octane value. AKI = (RON + MON) / 2. GASOLINE is regular, 87 AKI.

**Octane value** (USD/bbl per AKI point) = (premium - regular at the pump, USD/gal) x 0.38 / 6 x 42

- **Pump prices:** EIA weekly, conventional gasoline, Gulf Coast (PADD 3). Free, long history. The last published week is carried forward.
- **0.38** = wholesale spread / pump spread, average of four points: 0.50 (Argus, 14-06-2023), 0.21 (Argus, 14-02-2025), 0.37 (General Index, New York barges, August 2026), 0.44 (General Index, September 2026).
- **6** = 93 - 87 AKI. Platts uses the same straight line for its Gulf octane value.
- **Yearly values:** 2017 1.4, 2019 1.7, 2020 1.8, 2022 1.9, 2023 2.0, 2024 2.2, 2025 2.3.

| Component | AKI | RON / MON | Source | Premium 2025, USD/bbl |
|---|---|---|---|---|
| Reformate, RON 100 | 94.1 | 100 / 88.2 | Gary & Handwerk | +16 |
| Alkylate | 93.8 | 94.5 / 93.0 | Gary & Handwerk, C3 and C4 olefins | +15 |
| Reformate, RON 96 | 90.8 | - | average of RON 94 (89.2) and RON 98 (92.3), Gary & Handwerk | +9 |
| FCC gasoline | 85.9 | 91.0 / 80.7 | Gary & Handwerk, hydrotreated C5+ | -2 |
| HC light naphtha | 82.6 | 82.8 / 82.4 | Gary & Handwerk | -10 |
| Isomerate | 82.1 | 83.0 / 81.1 | Gary & Handwerk, once-through | -11 |

- Gary & Handwerk = Table 12.1, read in the Colorado School of Mines slides CBEN409, chapter 11.
- **Alkylate:** the table gives 96.6 for C4 olefins only, Argus quotes a 92.5 grade. We use 93.8, in between (our choice).

**Not repriced with octane**

- LSR and NAPHTHA: they have their own market price (C5_MB, NAP_NWE), which already includes their low octane.
- VGO and COKER_GASOIL: still 0.7 GASOLINE + 0.3 ULSD, as checked against Argus.
- These are transfer prices when the stream is processed. They change the margin of a unit, not the margin of the refinery.

**Limits**

- The ratio 0.38 is weak: four points between 0.21 and 0.50. The pump spread follows the trend, not the spikes (wholesale was about 50 c/gal at the end of September 2026).
- Reformate is probably too low: on 14-02-2025 Argus had it 19 USD/bbl above regular, the straight line with the wholesale spread of that day gives 9. Part of the rest is its low vapour pressure, which we do not price.
- No blending limits (octane, vapour pressure, benzene): every component is sold at its own value.
- **Effect** (old prices, average 2025, super complex): normal +1.2 WTI, +0.9 Mars, +0.5 Cold Lake; max gasoline +4.0, +3.0, +2.3 USD/bbl.

**Slurry and UCO**

- **Slurry:** unfiltered slurry is generally worth as much as No. 6 fuel oil (General Atomics). Carbon black makers used the Gulf high sulphur fuel oil as index; Birla Carbon moved to the 0.5 % grade on 01-08-2019 because of IMO 2020.
- **Its sulphur** is not in the assay. We use the sulphur of the VGO and the same 0.5 % threshold as the residues.
- **UCO:** no public price found. Topsoe describes it as a better FCC feed than untreated oil, so VGO is a prudent price.

### 1.5 Costs

Reviewed on 23-12-2026. One change: gas for hydrogen from 160 to 180 MMBtu per t. All the other numbers of `margin_model` stay.

- **Hydrogen** (USD/t) = 180 x Henry Hub + 300. Gas use from EIA (AEO 2026 assumptions, plant without carbon capture: 0.18 MMBtu per kg). The 300 covers operation and maintenance (about 140 in the EIA table) and part of the plant cost.
- **Total cost check:** Valero, US Gulf Coast, first nine months of 2025: 4.50 USD/bbl of operating expenses, without depreciation. Our super complex in 2025 (energy + variable + fixed, before the hydrogen change): WTI 3.5, Mars 4.4, Cold Lake 4.7.
- **Energy check,** thousand Btu per bbl of feed:

| Unit | Model | US DOE |
|---|---|---|
| CDU | 95 to 107 | 109 |
| VDU | 66 to 74 | 89 |
| Reformer | 337 | 264 |
| Hydrotreaters | 36 to 56 | 81 |
| Alkylation | 87 | 245 to 250 |
| FCC | 0, the coke it burns gives the heat | 183 |

- **Limit:** alkylation energy is too low, but the unit is small. The correction would be about 0.02 USD/bbl.
- **Limit:** no source found for the energy of coker and hydrocracker in this table, nor for the variable opex of each unit. Only the total is checked.
- **Not included:** depreciation, interest, taxes and the cost of capital.

## 2. Correlations and yields

### 2.1 Correlations

**Reformer (REF)** - before 23-12-2026: 84 + 0.25 x (N+2A - 68.3) for reformate, N+2A in weight %.

- **N+2A** = naphthenes + 2 x aromatics of the heavy naphtha (reformer feed). High = more reformate, less gas.
- **Reformate, vol %** = 142.7914 - 0.77033 x RON + 0.219122 x (N+2A), with N+2A in **volume %**. Source: Fahim, Fundamentals of Petroleum Refining, table 5.3, read from a second-hand copy; to be checked on the book.
- **Units:** the assays give N and A in weight %. Converted with typical densities: paraffins 0.700, naphthenes 0.775, aromatics 0.870. Yield goes back to weight % with reformate density 0.795 and the feed density of each crude.
- **RON (our choice):** 96 for normal and max diesel, 100 for max gasoline. More RON = less reformate.
- **H2:** the old rule stays until the book formula is verified: H2 of the mode (3.0, or 3.3 in max gasoline) + 0.04 x (N+2A - 68.3), N+2A in weight %.
- **Gas and LPG:** what is left, split as in the base yields.

| Reformate, weight % | Old | New, RON 96 | New, RON 100 |
|---|---|---|---|
| WTI Light | 84.0 | 88.5 | 85.2 |
| Mars | 77.8 | 84.1 | 80.8 |
| Cold Lake | 83.4 | 86.9 | 83.6 |

- **Check:** a semi-regenerative plant reports 81 to 86 weight % at RON 93 to 97, so the formula is a bit optimistic.
- **Price:** with the octane value of section 1.4, by RON of the mode.
- **Feed density:** the one of the cuts that carry naphthenes and aromatics (65 to 150 C), in every mode.

**Hydrogen consumption** - before 23-12-2026: fixed values (DHT 1.0, HC 2.5, KHT 0.15 weight % of feed). The treating cost of section 1.3 still uses the fixed 1.0 and 0.15, one number for all crudes.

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

**Catalytic cracker (FCC)** - before 23-12-2026: the same yields for every crude.

- **K factor** (Watson / UOP K) = (boiling point in degrees Rankine)^(1/3) / density. High = paraffinic, easy to crack. Low = aromatic: the catalyst cannot break the rings, so more LCO and slurry.
- **Boiling point:** our estimate, the middle of each VGO cut of the assay, weighted by volume.
- **Conversion** = 100 - LCO - slurry = conversion of the mode + 17.3 x (K - 12.46). WTI is the reference and keeps the yields of the mode.
- **Coke** stays fixed. Gasoline, C4, LPG and fuel gas change in proportion to (conversion - coke). LCO and slurry change in proportion to (100 - conversion).

| Normal mode, weight % | WTI | Mars | Cold Lake |
|---|---|---|---|
| K of the VGO | 12.46 | 11.74 | 11.34 |
| Conversion | 77.0 | 64.5 | 57.6 |
| Gasoline | 52.0 | 42.9 | 37.9 |
| C4 + LPG + fuel gas | 19.5 | 16.1 | 14.2 |
| LCO | 17.0 | 26.2 | 31.3 |
| Slurry | 6.0 | 9.2 | 11.1 |
| Coke | 5.5 | 5.5 | 5.5 |

- **Source of 17.3:** Processes 2026, 14(1), 110, laboratory unit, 21 feeds with K 11.1 to 12.1. The full formula is conversion = -198.338 + 17.337 x K - 35.203 x nitrogen % + 0.946 x catalyst activity. We only use the K part.
- **Checks on the slope:** 18.3 in the commercial unit of the same paper, about 15 in a Nigerian FCC (3 feeds), 24 to 29 on ten feeds with residue (Ng / Stratiev, our own fit).
- **Checks on the level:** the other sources give 61 to 65 for Mars and 49 to 56 for Cold Lake.
- **Limit, nitrogen:** left out (our choice, not in our data). It poisons the catalyst and would take roughly 3 to 6 more points off Cold Lake.
- **Limit, sulphur:** VGO with 2 to 3.5 % sulphur is usually hydrotreated before the FCC. We do not have that unit, so its cost and its better yields are missing (backlog IMP-023).
- **Limit, WTI:** its K (12.46) is above the range of the paper. It is only used as the reference point.
- **Effect** (old prices, average 2025): Mars -0.3 and Cold Lake -0.6 USD/bbl in complex, about half in super complex.

**Hydrocracker (HC) and H2S** - before 23-12-2026: 100 + H2 was sold as products, with no weight for the H2S.

- **Yields** depend on the mode, not on the crude. The unit adds H2 and opens the rings, so a harder feed needs more temperature and more H2 but reaches the same conversion. The H2 rule is above (2.5 + 0.19 x S%).
- **H2S:** the sulphur of the feed leaves as H2S, which is not a product. H2S = 1.063 x S% of the feed (34.08 / 32.06).
- **Products** = 100 + H2 - H2S. All products of the mode are scaled in proportion to reach this total.
- **H2S has no value** in the model. The sulphur sold would be worth little.
- **Same rule for the DHT.** Sulphur of the feed = straight-run gasoil and LCO weighted by mass. LCO sulphur is not in the assay: we use the sulphur of the VGO it comes from (assumed).

| Normal mode, super complex, weight % of feed | WTI | Mars | Cold Lake |
|---|---|---|---|
| HC: H2S | 0.2 | 2.5 | 3.7 |
| HC: products | 102.4 | 100.5 | 99.5 |
| DHT: H2S | 0.1 | 1.6 | 2.5 |
| DHT: products | 100.6 | 99.4 | 98.5 |

- **Check on the H2 rule:** H2 needed = hydrogen in the products - hydrogen in the feed (feed hydrogen % = 26 - 15 x density, typical values for the products). It gives 1.9 / 2.7 / 3.2 against 2.5 / 2.9 / 3.2 of our rule.
- **Effect** (old prices, average 2025, super complex): HC -0.5 Mars and -0.8 Cold Lake, DHT -0.3 Mars and -0.5 Cold Lake USD/bbl.
- **Limit:** the split between naphtha, jet and diesel is a typical value. We found no good public table by mode.
- **Limit:** the sulphur of the coker gasoil is not in the assay. We use the sulphur of the VGO for the whole HC feed.

**Other units**

- **ISOM:** no change, 97 % isomerate (Penn State FSC 432 gives the same number).
- **NHT:** no change, 99 % treated naphtha. The sulphur of the naphtha is low, so the H2S is ignored.
- **KHT:** H2S taken out of the products with the same rule as the DHT, using the kerosene sulphur of the assay. Effect about -0.05 USD/bbl for Mars and Cold Lake.
- **ALKY:** no change, 94 % alkylate, 5 % LPG, 1 % fuel gas of the FCC C4.
  - One butylene (56 kg) + one isobutane (58 kg) = 114 kg of alkylate.
  - Typical FCC C4 (Ullmann): 37 % isobutane, 50 % butylenes, 13 % butane. Using all the butylenes needs 52 of isobutane, so 15 are missing.
  - Buying it would give about 102 alkylate and 13 LPG. Without it, about 73 alkylate. Our 94 therefore assumes that the missing isobutane is available.
  - **Limit:** the purchase of isobutane is not in the model. Estimated effect below 0.1 USD/bbl (backlog IMP-024).

### 2.2 Yields by mode

No change to the modes (agreed). Yields for WTI, weight %; the crude effects of 2.1 come on top.

| Lever | Max gasoline | Normal | Max diesel |
|---|---|---|---|
| Naphtha to the reformer, up to | 175 C | 150 C | about 140 C |
| End of the gasoil | 350 C | 370 C | about 390 C |
| Reformer, RON | 100 | 96 | 96 |
| FCC, conversion | 83 | 77 | 66 |
| FCC, gasoline / LCO / slurry | 55 / 12.5 / 4.5 | 52 / 17 / 6 | 45 / 25 / 9 |
| HC, naphtha / jet + diesel | 45 / 44 | 25 / 65 | 15 / 77 |
| HC, base H2 | 2.8 | 2.5 | 2.5 |

- **VGO split, super complex:** 65 % to the FCC, 35 % to the HC, in every mode (50/50 until 25-12-2026). Source: PADD 3 capacities, FCC 2.74 and HC 1.43 million barrels per stream day, so 66/34 (EIA refcap 2026). The coker gasoil still goes only to the HC. Complex: 100 % to the FCC.
- Coker, ISOM, NHT, KHT and DHT have the same yields in every mode. ALKY follows the C4 of the FCC.
- **RON 100 in max gasoline** gives less reformate than RON 96. It only pays with the octane value of 1.4.
- **Check, FCC:** a KBR pilot test at conversion 66 gives gasoline 47, LCO 24, slurry 9.
- **Limit, FCC in max diesel:** the K rule brings the conversion to 53 for Mars and 47 for Cold Lake, below the lowest KBR test (59). We keep it (our choice).
- **Limit, HC in max diesel:** the hydrogen balance suggests about 0.3 less H2 than in normal mode. We keep 2.5.

## 3. Margins with the new model

Coded on 23-12-2026. Chain: price scripts, `octane.py`, `price_deck.py`, `mass_balance.py`, `margins.py`, all run by `runners/run_refining_pipeline.py`.

- **Net margin** = products - crude - energy - variable and fixed costs. Gasoline and ULSD at full price.
- **Net margin after RIN** = net margin - RIN cost x barrels of gasoline and ULSD made, per barrel of crude. This is the one to look at.
- **One price per stream:** the old separate sale prices are gone, because section 1.3 already gives market type prices. Only the surplus H2 has its own value (fuel).
- **History** starts on 10-01-2017 (it was 14-06-2006): crude and RIN prices do not go further back.

Super complex, normal mode, average 2025, USD/bbl. Test with one pump price per month instead of weekly:

| | WTI | Mars | Cold Lake |
|---|---|---|---|
| Old model | 13.9 | 13.2 | 15.6 |
| New yields | +0.6 | -0.3 | -1.4 |
| New crude prices | -0.4 | -1.2 | -1.9 |
| New product prices and H2 cost | -1.1 | -1.0 | -0.9 |
| Octane value | +1.2 | +0.9 | +0.5 |
| **Net margin** | **14.3** | **11.5** | **11.9** |
| RIN cost | -3.5 | -3.5 | -3.6 |
| **Net margin after RIN** | **10.8** | **8.0** | **8.2** |

The table above has the old VGO split, 50/50. With 65/35 and weekly pump prices, margin after RIN, USD/bbl:

| Super complex | WTI | Mars | Cold Lake |
|---|---|---|---|
| Normal, 2025, 50/50 | 10.8 | 8.1 | 8.3 |
| **Normal, 2025, 65/35** | **10.7** | **7.9** | **8.0** |
| Max gasoline, 2025, 65/35 | 11.5 | 8.3 | 8.5 |
| Max diesel, 2025, 65/35 | 11.1 | 8.4 | 8.3 |
| Normal, 18-12-2026, 50/50 | 18.9 | 19.9 | 22.8 |
| **Normal, 18-12-2026, 65/35** | **18.4** | **19.3** | **22.0** |

The HC earns more than the FCC, above all when diesel is expensive, so the margin goes down. Daily changes are almost the same (correlation above 0.999).

- **Check:** Valero, US Gulf Coast, January to September 2025: refining margin 11.24 - operating expenses 4.50 = 6.7 USD/bbl before depreciation. Ours after RIN in the same months: WTI 9.8, Mars 6.7, Cold Lake 7.1. Valero runs a mix of crudes, with stops and real blending limits, so a model a bit above is expected.
- **Limit, 20-04-2020:** WTI was negative that day, so the margin (above 60 USD/bbl) has no meaning. Leave it out of averages.

## 4. Roll-adjusted margin

Coded on 23-12-2026 in `crude_prices.py` (contract month) and `margins.py` (adjustment). Columns in `refinery_margin.parquet`.

**Why:** all prices are for the contract month of CL M1. When CL moves to the next month the margin jumps, even if no price moved. 23-03-2026, WTI super complex normal: the margin after RIN fell 16.8, but on the same contract it fell only 5.0.

**Rule**
- **One roll for everything:** crude, products and intermediates move to the next month on the same day, on the CL calendar. This also applies when the other contract is still trading: in mid March 2026 April ULSD was alive, but the refinery buys May crude, so it sells May ULSD. Mixing the two months would not be a margin.
- **Roll day:** 3 weekdays before the CL last trade date, or the last trading day before it. It is the rule of `calculators/roll_adjust.py`, and gives the same contract as the CL `radj` file on all 2,502 days.
- **Diffs:** always the diff of the same month as the CL contract. MEH April = CL April + HOU_CL April. CL was the first contract to expire in all 120 months from 2017 to 2026, so on the roll day both months have a price.
- **Gap** = margin on the new month - margin on the old month, both on the roll day. It is added to all the days before. 17-03-2026: May 17.1 - April 26.2 = -9.1.
- **Adjusted on the margin, not on each price:** the margin is a sum of prices, so the result is the same when all roll on the same day. The single `radj` files cannot be used: they exist only for CL, RB and HO, and RB and HO roll on other days.
- **Cold Lake:** the monthly averages of its daily drivers always come from CL M1, so the roll changes only the contract.

| Column | Meaning | Use it for |
|---|---|---|
| `net_after_rin_usd_bbl` | real margin, CL M1 month | level, averages, comparison with refiners |
| `radj_chg_usd_bbl` | daily change, same contract on both days | signals, volatility, correlations |
| `radj_usd_bbl` | sum of those changes, last value = margin on the rolled month | charts of the trend, z-score |
| `roll_day` | True on the day of the roll | checks |
| `matkey` | contract month of the real margin | checks |

**Limits**
- The level of `radj_usd_bbl` has no meaning: it falls to about -76 in the past for WTI, because the gaps add up. Never read it as a margin.
- It removes the roll, not the noise of the inputs. The EIA spot can move a lot in one day: on 15-10-2026 gasoline fell 10.2 and jet 9.6, and the margin 10.5.
- It does not solve the look-ahead: EIA, RIN and WCS figures are dated on the day they refer to, not on the day they were published (IMP-025).

## 5. Looking forward

Agreed on 25-12-2026 as the next improvements. **Not coded.** Before each one: discuss the hypotheses, then code.

### 5.1 Blending model and RVP (IMP-010)

**Today:** each gasoline component is sold alone, at GASOLINE + (AKI - 87) x octane value. There is no pool, no vapour pressure (RVP) and no butane.

**Idea:** a separate model after the mass balance.

| | |
|---|---|
| In | Barrels of each component, plus butane bought at C4_MB |
| Limits | AKI >= 87, RVP by season; later sulphur and benzene |
| Out | The blend worth the most. Its value replaces the price component by component |

- **AKI >= 87, not = 87:** extra octane has a value, so the plant should not be forced to throw it away. But not all of it can be sold as premium: this upper limit is still to define.
- **AKI of the pool today:** average weighted by barrels. Super complex 87.6 to 90.6. Below 87 only Cold Lake in hydroskimming and complex, normal and max diesel (85.9 to 86.8).
- **RVP rule:** RVP is measured at one fixed temperature (100 F), so there is no need for Antoine or a molecular model. The blend follows RVP^1.25, averaged by volume (CBEN409, chapter 11).
- **RVP of the components, psi:** n-butane 52, reformate about 3, alkylate 4.6 to 5.7, isomerate 13.5. FCC gasoline and HC light naphtha still to find.
- **First test, 14-02-2025:** with a limit of 13.5 psi, one barrel of reformate takes 0.19 barrels of butane. Butane costs 43.5 and becomes gasoline at 89.6: about +10 USD/bbl, octane included. This explains the gap with Argus (19 above regular, our straight line gives 9). One date only. With 9 psi it is about +5.
- **Effect on the margin, rough upper limit:** super complex Mars, 2025 prices: 0.7 USD/bbl of crude in summer, 2 in winter.
- **To verify:** the RVP limits by month on the Gulf. 9 and 13.5 psi are our assumption.
- **Other weak point:** the AKI of each component is a typical value (Gary & Handwerk), the same for every crude. Only the reformate changes with the mode.

### 5.2 Capacities and single refineries (IMP-008, IMP-027)

**Today:** four ideal plants with no limits. Each unit takes all the feed it gets, so every crude has a plant of the right size and an empty coker costs nothing. This is why WTI looks better than Mars in the super complex.

Feed of each unit, % of the CDU, super complex, normal mode:

| Unit | PADD 3 total | WTI | Mars | Cold Lake |
|---|---|---|---|---|
| VDU | 44 | 20 | 48 | 61 |
| Coker (PADD 3: all thermal cracking) | 16 | 4 | 25 | 32 |
| FCC | 26 | 10 | 15 | 19 |
| HC | 14 | 9 | 18 | 18 |
| Reformer | 18 | 30 | 23 | 19 |

Source: EIA Refinery Capacity Report 2026, Table 1, 58 refineries, barrels per stream day.

**Option A: one average plant with limits.** Simple, but no real refinery looks like the average.

**Option B: real plants, one by one (preferred).** The same report gives the capacities plant by plant (Table 3). Examples, % of the CDU, read from the PDF and to be checked on the original table:

| Plant | Coker | FCC | HC | Like our |
|---|---|---|---|---|
| Krotz Springs | 0 | 41 | 0 | complex |
| Placid, Port Allen | 0 | 30 | 0 | complex |
| Marathon Garyville | 17 | 23 | 20 | super complex |
| Citgo Lake Charles | 22 | 30 | 10 | super complex |
| ExxonMobil Baton Rouge | 23 | 46 | 5 | super complex, FCC type |
| Chevron Pascagoula | 28 | 24 | 32 | super complex, coker and HC type |

- **Rules to agree:** feed above the capacity is sold as an intermediate; fixed costs are paid on the capacity and not on the feed; a mix of crudes, because no single crude fills a plant well.
- **Start** with 5 or 6 plants, each one a block in `refining.yaml`.

**V3: every refinery optimised.** At the prices of the day each plant chooses the crude mix and the mode with the best margin, within its limits. The sum is weighted by capacity. One model, two readings:

| Reading | Question | Use |
|---|---|---|
| Crude | How much is each grade worth to the refiner, against its market differential? | Which grade is pulled: crude differentials |
| Products | How much gasoline and diesel come out, and how is it changing? | Future supply of products: HO against RB, cracks |

- **Limits:** similar plants all make the same choice on the same day, so the size of the move is exaggerated: use the direction. Prices are given, so the model shows where the pressure is and not where the market ends.
- **Needs:** 5.1, publication dates (IMP-025), more crudes with assay and price (LLS, WTI Midland, an imported medium sour).
- **Test before any trading use:** when the model moves to diesel, the EIA distillate yield of PADD 3 should rise in the following weeks.
