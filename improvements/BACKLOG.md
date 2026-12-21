# Backlog: refinery margin engine

Source: report v1 (`reports/04_refinery_margin_model.pdf`) review, 20-12-2026.

| Id | Topic | Problem in v1 | Proposed approach | Prio | Status |
|---|---|---|---|---|---|
| IMP-001 | Crude differentials (MEH, Mars, Cold Lake vs WTI) | Fixed diffs in `price_deck` (Mars WTI−1.5, Cold Lake WTI−5); MEH not used | Check FINZDATA coverage of CME Argus/NE2 diff futures (WTI Houston, Mars, WCS Houston/Hardisty). Fallbacks: EIA monthly first-purchase / refiner acquisition costs, Alberta monthly WCS | P1 | discussing |
| IMP-002 | Fuel oil prices (LSFO, HSFO, VR fuel) | LSFO = ULSD−20 overprices residue; breaks the WTI config ladder | Short term: LSFO = Brent + x, VR fuel off Brent (Brent+5 test already done in v1). Target: market prices (USGC 3% HSFO, 1% / 0.5% fuel oil swaps) | P1 | discussing |
| IMP-003 | Intermediate and assumed product prices | Naphtha, kero, gasoil, VGO, residue, LCO, slurry, petcoke, C4s are spreads we picked | Look for market proxies: Mt Belvieu NGLs (normal butane, isobutane, natural gasoline), naphtha swaps, VGO/HSFO swaps; keep spreads only where no market exists and flag `assumed` | P1 | open |
| IMP-004 | VGO characterisation for FCC and HC | FCC/HC yields fixed, same for every crude | Add VGO properties per assay (API/density, Watson K, S, N, CCR, Ni+V). FCC: conversion and coke vs K and CCR, metals penalty. HC: H2 and yields vs S and N. Same pattern as the coker correlation | P2 | open |
| IMP-005 | Quality-based pricing (octane, cetane) | All gasoline components priced as gasoline; no octane credit | Step 1: price = base + (RON_comp − RON_pool) × $/octane-bbl. Step 2: pool blending with specs (RON/MON, RVP, S, benzene) | P2 | open |
| IMP-006 | Sulphur balance and hydrotreater severity | DHT/NHT/KHT H2 and yields fixed, not scaled with feed S | Track S per stream; H2 = a + b × S removed (+ extra for LCO/coker gasoil); H2S → sulphur sales. Effect on margin small (~$0.1/bbl) but needed for realism and for heavy sour crudes | P3 | discussing |
| IMP-007 | Coker and reformer correlations | Coker = Gary & Handwerk (CCR); reformer = our own linear N+2A assumption | Document both; replace the reformer slope with literature charts (C5+ yield vs N+2A at RON) | P2 | discussing |
| IMP-008 | Unit capacities | No capacity limits; units take all feed | EIA Refinery Capacity Report: downstream capacity / CDU capacity per PADD → "average PADD 3 refinery" ratios; excess feed sold as intermediate | P2 | open |
| IMP-009 | Off-spec kero | Raw kero sold at jet−3 in configs without KHT | Route kero share to the diesel pool (DHT) via routing split; pick the best of jet vs diesel later | P3 | open |
| IMP-010 | Blending | No blending model | After IMP-005: LP blend of gasoline and diesel pools | P3 | open |
| IMP-011 | Crude–config blockers | Any crude runs in any config | Rules like "WTI too light for coker", min/max API and S per config | P3 | open |
| IMP-012 | Barchart Premier trial download (started 20-12-2026, cancel ~15-01-2027) | Need market history for crude diffs, fuel oil, NGLs, Gulf products | Download continuous nearby (+ next 12 contracts if budget) for: P1 IH1 (WTI Houston vs WTI TM), JYV (Mars vs WTI TM), JYX (Mars cal swap), IWG (WCS Hardisty), LLS vs WTI, WTI Midland vs WTI, WCS Houston if listed, USGC HSFO 3%, 1% FO, 0.5% VLSFO; P2 Mt Belvieu propane/butane/isobutane/natural gasoline, USGC CBOB/87/premium, USGC jet, USGC ULSD; P3 naphtha swap, Dubai vs Brent, ASCI. Save to data_raw_manual/barchart/ (outside data/) | P1 | in progress |
