"""Two checks made before the margin strategy, in-sample only and with no PnL.

    run_crack_correlation()  weekly changes of the 36 margins against RB-CL, HO-CL and the 3-2-1
    run_reaction_delay()     weeks between a margin signal and the reaction of US refiners (EIA)

Run from the repo root:  python -m strategies.v1.margin_checks
"""

import pandas as pd

from backtest.io import load_px
from strategies.v1.margin import load_margin, refiners_moved
from utils.paths import get_data_root


IS_END = "2022-12-31"
PLANTS = {"wti": {"config": "complex", "crude": "wti_light"},
          "mars": {"config": "super_complex", "crude": "mars"}}


def run_crack_correlation() -> pd.DataFrame:
    """Correlation of weekly roll-adjusted changes, one row per refinery x crude x mode."""
    cracks = pd.DataFrame({
        t: load_px(t, "live", "radj", "outright").query("mseries == 1").set_index("_date")["value"].sort_index().diff()
        for t in ("RB_CL", "HO_CL")
    })
    cracks["CRACK_321"] = (2 * cracks["RB_CL"] + cracks["HO_CL"]) / 3
    rows = []
    for path in sorted((get_data_root() / "refining").glob("*/*/*/refinery_margin.parquet")):
        config, mode, crude = path.parts[-4:-1]
        change = load_margin({"config": config, "crude": crude}, mode)["chg"].rename("margin")
        daily = pd.concat([change, cracks], axis=1, join="inner").dropna().loc[:IS_END]
        weekly = daily.resample("W-FRI").sum(min_count=1).dropna()
        rows.append({"config": config, "crude": crude, "mode": mode,
                     **{t: round(weekly["margin"].corr(weekly[t]), 2) for t in cracks}})
    table = pd.DataFrame(rows)
    print(table.to_string(index=False))
    return table


def run_reaction_delay(max_weeks: int = 12) -> pd.DataFrame:
    """Correlation between the 4-week change of the signal and that of the EIA series n weeks later."""
    out = {}
    for ticker, name in (("RB_HO", "switch -> gasoline share"), ("CRACK_321", "margin -> utilization")):
        moved = refiners_moved(ticker).loc[:IS_END]
        lines = []
        for plant in PLANTS.values():
            if ticker == "RB_HO":
                x = load_margin(plant, "max_gasoline")["level"] - load_margin(plant, "max_diesel")["level"]
            else:
                x = load_margin(plant, "normal")["level"]
            x = x.loc[:IS_END].rolling(5).mean().reindex(moved.index, method="ffill", limit=5).diff(4)
            lines.append([x.corr(moved.shift(-n)) for n in range(max_weeks + 1)])
        out[name] = pd.DataFrame(lines).mean().round(2)
    table = pd.DataFrame(out).rename_axis("weeks_later")
    print(table.to_string())
    return table


if __name__ == "__main__":
    run_crack_correlation()
    run_reaction_delay()
