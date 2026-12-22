# Refinery margin model: assumptions

## 1. Prices

### 1.1 Crude prices

All prices in USD/bbl. Reference: CL (WTI Cushing), front month M1.

| Crude | Formula | Source | Type |
|---|---|---|---|
| MEH (WTI Houston) | CL + HOU_CL | Barchart IH1, Argus WTI Houston vs WTI trade month | market |
| MARS | CL + MARS_CL | Barchart JYV, Argus Mars vs WTI trade month | market |
| CLK (Cold Lake) | CL - 20 + 8.8 = CL - 11.2 | no market price; fixed numbers | assumed |

**CLK**
- `-20`: quality and location discount to WTI at Hardisty. Our choice, constant over the whole history.
- `+8.8`: pipeline cost from Hardisty to the US Gulf. South Bow (Keystone) uncommitted heavy crude tariff, in force from 01-09-2026 (FERC No. 7.44.0). Applied to the whole history.
- Limit: CLK moves one-for-one with WTI, so it does not capture changes in the heavy/sour discount. To be replaced under IMP-021.

**Contract month**
- The contract month is the one of CL M1. Diffs are matched on `matkey`, not on `mseries`.
- Why: CL expires a few days before the diffs. In those days CL M1 pairs with the diff's M2.

**Data**
- Source: `data/prices/historical`, daily, from 05-12-2016 to 18-12-2026 (no daily source after that, IMP-019).
- Missing diff: forward filled with the last value of the same contract month (4 days: 30-11-2018, 02-09-2020, 24-05-2021, 21-06-2023). These rows are marked `filled`.
- Negative WTI on 20-04-2020 (CL = -37.63) is kept as it is.

### 1.2 Final products

### 1.3 Intermediates

## 2. Correlations and yields

### 2.1 Correlations

### 2.2 Yields
