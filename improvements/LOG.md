Log (newest first)
22-12-2026
IMP-012 done. Barchart trial: 30 roots downloaded, loaded and QC'd. Cancel the trial around 15-01-2027.
config/barchart.yaml verified vs cmegroup.com / ice.com and corrected: IH1 HIL→HTT, IWU FF→WTT, IID ICE/MF3→NYMEX/R5F, IIE ICE/MF4→NYMEX/S5F, first_contract F15→F17 for JLY/JMF/JMM/JB0/J7Q (no F15–Z16 on Barchart), JFH name (WTS vs WTI), expiry_rule text, expiry_rule_code on every root.
Official expiry calendar snapshot config/expiry_official.csv (CME ProductCalendar + ICE expiry pages, 30 roots, 2,051 live contracts, pulled 22-12-2026).
utils/expiry_rules.py: new rules trade_month_25, swap_month_end (NYSE), swap_month_end_eu (UK), swap_month_end_asia (SG); Brent pre-H16 rule + New Year's Eve exception (Feb contract 1 bday earlier, also Murban); bug fix: UK calendar now holidays.UK(subdiv="ENG") (August bank holiday was missing, e.g. BV26 LTD 28-08 not 31-08). Backtest: 2,051/2,051 exact vs official CSV, 171/171 vs expiry.yaml. New check_rules_against_official_csv().
utils/barchart_expiries.py: LTD priority = expiry.yaml > expiry_official.csv > validated rule (back-propagated to history). Barchart's last print no longer sets dates; it only feeds QC flags (ok / truncated / late_print / live) in logs/barchart_expiry_qc_<date>.csv. Rebuilt expiry_barchart.yaml: identical except MUR G27/G28 (31-12 → 30-12, NYE rule).
New qc/qc_barchart_contracts.ipynb (read-only): per root coverage, expiry vs rule/official, gap days, bad values (NaN, OHLC, ×100 ticks, spikes vs neighbour maturities, flat-curve days, stale M1–M3 runs), M1–M6 coverage; run_qc_all() = one row per root.
IMP-020 done (downgraded P3): M1/M2 clean everywhere except GAS92_SG 2021–24, WTS_CL/MID_CL minor, EFS dead after 2022. Mid-curve holes masked, no re-download. Barchart feed holes on 13-03-2020 and 02-09-2020 for most swaps.
Backlog: IMP-021 heavy slate proxy, IMP-022 USGC gasoline/jet + RINs (renumbered from the thread's 013/014, which clashed with repo ids).
21-12-2026
Barchart: 13 new roots added to config/barchart.yaml and loaded to data/prices/historical (all monthly-avg swaps, M1–M12, frozen at 18-12-2026, no finzdata coverage): DUB_CAL (JDC, $/bbl), EFS (JDB, Brent−Dubai $/bbl, cross-check only, ends 09-12), WTS_CL (JFH, diff vs CL, cl_calendar), C4_MB / IC4_MB (JD0/J8I, $/gal), NAP_NWE (JUN), EBOB_NWE (J7H), FO05_RDAM (IID, ICE MF3, from 2021), GO_SG (JSG, $/bbl), GAS92_SG (J1N, $/bbl), FO380_SG (JSE), FO05_SG (IIE, ICE MF4, from 2021), NAP_MOPJ (JJA). $/t to_bbl: naphtha 1/8.9, Eurobob 1/8.33, fuel oil 1/6.35 (to confirm). JUB (Dated) skipped.
Barchart fixes appended (append-only): IWU/15 (IWUX26), JE5/15 (JE5Q22), JMM batch 14. expiry_barchart.yaml rebuilt (30 roots). Drive backup of the 16 raw files done.
stdize_barchart: optional per-root qc: in barchart.yaml; spike_ratio drops x/100 ticks from outright only (raw untouched, log logs/barchart_qc_<date>.csv). On for J7H (0 dropped: the Dec-2016 ticks are before the curve start). JFH flat identical marks (25-09-2026) kept on purpose.
Curve gaps from truncated contracts, see IMP-020 (GAS92_SG, FO05_RDAM, EBOB_NWE worst). Downloads paused while owner reviews the data.
Overlap check Barchart vs finzdata (utils/check_overlap.py, 02-11 → 18-12-2026): settles identical; finzdata OI = 0 and partial volume on preliminary days; HO/RB rounded to 3dp by our standardizer; Barchart M18 vs finzdata M24.
Prices step 1: copied to data/prices/historical (Barchart, 20 tickers) and data/prices/live (finzdata, 7 tickers), verified; PRICE_SOURCES flipped (barchart kept as alias of historical). Old trees untouched.
Raw backup moved from Google Sheets to Google Drive (utils/backup_drive.py): Barchart once, finzdata daily (prices_backup_drive); Sheets job removed, sheet kept as archive.
Prices step 2: standardizers/stitch_live.py stitches Barchart history into live (Barchart wins, M18 cap, preliminary OI/volume excluded); called at the end of stdize_finzdata. All calcs rebuilt from 2014.
Fetcher: append_new_raw_parquet(upgrade_preliminary=True) replaces preliminary rows with final (1,196 rows upgraded on first run). stdize_finzdata now rounds to 4dp.
roll_adjust: maturities missing from expiry.yaml filled from expiry_barchart.yaml.
schedule.yaml: prices_fetch output path fixed (was the stale data/tickers, which silently skipped calcs/CTA).
20-12-2026
Free daily crude diffs not available (EIA Table 19 stops Jun-2025). Started Barchart Premier 30-day trial; download list = IMP-012. Separate thread: "Barchart Data".
Report v1 reviewed. Backlog created (IMP-001 to IMP-011).
Agreed priority: market prices first (crude diffs, fuel oil, intermediates), then VGO characterisation and quality pricing.
19-12-2026
Report v1 published: reports/refining/04_refinery_margin_model.pdf (22 pages).
Engine v1: 4 configs × 3 modes × 3 crudes, 14-06-2006 to 15-12-2026.
20-12-2026
Found new data on barchart - got premium sub trial and pulling as many data as possible
define the restructuring of prices data. From data/tickers to data/{provider_name}/tickers
23-12-2026
Report published: reports/refining/05_refinery_model_hypothesis.pdf (prices, octane, yields and costs agreed for the refinery model; yields and octane not coded yet).
reports/ split into refining, books_strategies and models.
Refinery engine v2: new yields (reformer, H2, FCC, H2S), market prices, octane value and net margin after RIN. History from 10-01-2017. Results in refining/REFINERY_HYP.md section 3.
Roll-adjusted margin: price tables on two contracts (front and roll, 3 weekdays before the CL expiry), new columns radj_usd_bbl, radj_chg_usd_bbl, roll_day and matkey in refinery_margin.parquet. The real margin does not change. Rules in refining/REFINERY_HYP.md section 4.
Report published: reports/refining/06_refinery_margin_model_v2.pdf.
25-12-2026
Super complex: VGO split FCC / HC from 50/50 to 65/35 (PADD 3 capacities, EIA refcap 2026). Margin after RIN 0.1 to 0.3 USD/bbl lower on average in 2025. Report 06 still shows 50/50. Blending and capacities / single refineries written in refining/REFINERY_HYP.md section 5.
