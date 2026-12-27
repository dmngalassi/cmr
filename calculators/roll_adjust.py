from datetime import date

import pandas as pd
import yaml

from utils.paths import get_config_root, get_px_root
from utils.savers import save_formatted_parquet


STANDARD_COLUMNS = [
    "valuedate",
    "asof",
    "type",
    "matkey",
    "mseries",
    "value",
    "uom",
]

ROLL_FILES = {
    "outright": "outright.parquet",
    "ts12": "ts12.parquet",
    "ts14": "ts14.parquet",
    "ts26": "ts26.parquet",
    "ts112": "ts112.parquet",
}

MAX_MSERIES = 12
ROLL_BUSINESS_DAYS_BEFORE_LTD = 3


def shift_calendar_for_near_leg(expiries: dict, near_start: int) -> dict:
    """Calendar for a time-spread file whose rows are labelled by an M<near_start> near leg.

    A row labelled X (near leg = M<near_start>) leaves the front of the spread
    strip when the contract (near_start - 1) months before X rolls out of M1.
    So X gets that contract's date. near_start = 1 (ts12, ts14, ts112): unchanged.
    Example ts26 (near_start 2): row Dec-26 gets LTD(Nov-26) -> rolls with Nov-26.
    Matkeys without a predecessor in the calendar keep their own date.
    """
    shift = int(near_start) - 1
    if shift <= 0:
        return expiries
    shifted = {}
    for matkey, expiry in expiries.items():
        period = pd.Period(f"{matkey[2:]}-{matkey[:2]}", freq="M") - shift
        previous = f"{period.month:02d}{period.year}"
        shifted[matkey] = expiries.get(previous, expiry)
    return shifted


def run_roll_adjust(
    source: str = "live",
    tickers: list[str] | None = None,
    files: list[str] | None = None,
    expiries: dict | None = None,
):
    """Roll-adjust primitive futures and configured synthetic spreads.

    Defaults reproduce the daily pipeline (calendars from expiry.yaml).
    source     : price source to read/write (utils.paths.PRICE_SOURCES)
    tickers    : restrict roots and synthetic spreads to this list
    files      : restrict ROLL_FILES keys (e.g. ["outright", "ts12"])
    expiries   : {root: {matkey: last_trade_date}} used instead of
                 expiry.yaml; spread calendars are still built from legs.
    """
    if expiries is None:
        with (get_config_root() / "expiry.yaml").open(encoding="utf-8") as file:
            expiry_config = yaml.safe_load(file)
        # Stitched live history (prices step 2) goes back to 2014: fill maturities missing
        # from the official calendar with config/expiry_barchart.yaml. Official dates win;
        # only roots already in expiry.yaml are extended.
        barchart_path = get_config_root() / "expiry_barchart.yaml"
        if barchart_path.exists():
            with barchart_path.open(encoding="utf-8") as file:
                barchart_config = yaml.safe_load(file) or {}
            for root, official in expiry_config.items():
                expiry_config[root] = {**barchart_config.get(root, {}), **official}
    else:
        expiry_config = expiries

    roll_files = ROLL_FILES
    if files is not None:
        roll_files = {name: ROLL_FILES[name] for name in files}

    with (get_config_root() / "spreads.yaml").open(encoding="utf-8") as file:
        spreads_config = yaml.safe_load(file)

    asof = date.today().strftime("%d-%m-%Y")

    # Normalize the primitive futures expiry calendars.
    ticker_expiries = {
        ticker: {
            str(matkey).zfill(6): pd.Timestamp(expiry).normalize()
            for matkey, expiry in expiries.items()
        }
        for ticker, expiries in expiry_config.items()
    }

    # Build synthetic spread calendars from the component leg calendars.
    for section in ("locational_spreads", "crack_spreads"):
        for spread_name, spread_config in spreads_config.get(section, {}).items():
            if tickers is not None and spread_name not in tickers:
                continue

            roll_rule = spread_config.get("roll_expiry")
            if roll_rule != "earliest_leg":
                raise ValueError(
                    f"{spread_name}: expected roll_expiry='earliest_leg', "
                    f"found {roll_rule!r}."
                )

            if spread_config.get("align_by") != "matkey":
                raise ValueError(
                    f"{spread_name}: roll adjustment currently requires "
                    "align_by='matkey'."
                )

            legs = list(spread_config["legs"])
            if len(legs) < 2:
                raise ValueError(
                    f"{spread_name} needs at least two legs; found {len(legs)}."
                )

            missing_roots = [
                root for root in legs if root not in ticker_expiries
            ]
            if missing_roots:
                raise ValueError(
                    f"{spread_name}: no expiry calendar found for "
                    f"component roots {missing_roots}."
                )

            common_matkeys = set.intersection(
                *(set(ticker_expiries[root]) for root in legs)
            )
            if not common_matkeys:
                raise ValueError(
                    f"{spread_name}: component legs have no common maturities "
                    "in the expiry calendar."
                )

            ticker_expiries[spread_name] = {
                matkey: min(ticker_expiries[root][matkey] for root in legs)
                for matkey in common_matkeys
            }

    if tickers is not None:
        ticker_expiries = {
            ticker: calendar
            for ticker, calendar in ticker_expiries.items()
            if ticker in tickers
        }

    time_spread_config = spreads_config.get("time_spreads", {})

    for ticker, ticker_calendar in ticker_expiries.items():
        print(f"\nRoll-adjusting {ticker}...")

        fixed_root = get_px_root(ticker, source) / "fixed"
        radj_root = get_px_root(ticker, source) / "radj"

        for data_type, filename in roll_files.items():
            input_path = fixed_root / filename

            # Time-spread rows are labelled by their near leg: shift the
            # calendar when the near leg is not M1 (ts26 near = M2).
            near_start = time_spread_config.get(data_type, {}).get("near_start", 1)
            expiries = shift_calendar_for_near_leg(ticker_calendar, near_start)

            if not input_path.exists():
                raise FileNotFoundError(
                    f"Fixed {data_type} file not found: {input_path}"
                )

            fixed = pd.read_parquet(input_path)

            missing_columns = [
                column
                for column in STANDARD_COLUMNS
                if column not in fixed.columns
            ]
            if missing_columns:
                raise ValueError(
                    f"{input_path} is missing columns: {missing_columns}"
                )

            if fixed.empty:
                print(f"{ticker} {data_type}: no rows to process.")
                continue

            data = fixed.copy()
            data["_date"] = pd.to_datetime(
                data["valuedate"],
                format="%d-%m-%Y",
            )
            data["_matkey"] = data["matkey"].astype(str).str.zfill(6)
            data["_maturity_date"] = pd.to_datetime(
                data["_matkey"],
                format="%m%Y",
            )
            data["_mseries"] = pd.to_numeric(
                data["mseries"],
                errors="raise",
            ).astype(int)
            data["_value"] = pd.to_numeric(
                data["value"],
                errors="coerce",
            )

            if data.duplicated(["_date", "_matkey"]).any():
                raise ValueError(
                    f"{input_path} contains duplicate valuedate/matkey rows."
                )

            missing_expiries = sorted(set(data["_matkey"]) - set(expiries))
            if missing_expiries:
                raise ValueError(
                    f"{input_path} has maturities without expiry dates: "
                    f"{missing_expiries}"
                )

            # Group each day's fixed curve by maturity.
            daily_data = {
                pd.Timestamp(valuedate): (
                    day.sort_values("_maturity_date")
                    .set_index("_matkey", drop=False)
                )
                for valuedate, day in data.groupby("_date", sort=True)
            }

            trading_dates = sorted(daily_data)
            if not trading_dates:
                print(f"{ticker} {data_type}: no rows to process.")
                continue

            first_date = trading_dates[0]
            latest_data_date = trading_dates[-1]

            def scheduled_roll(last_trade_date) -> pd.Timestamp:
                """Three weekdays (Mon-Fri) before the last trade date."""
                scheduled_date = pd.Timestamp(last_trade_date).normalize()
                weekdays_counted = 0
                while weekdays_counted < ROLL_BUSINESS_DAYS_BEFORE_LTD:
                    scheduled_date -= pd.Timedelta(days=1)
                    if scheduled_date.weekday() < 5:
                        weekdays_counted += 1
                return scheduled_date

            # 1. Effective roll date per contract: the date it leaves the
            # strip. Normally three weekdays before LTD; if the outgoing and
            # next contract are not both priced then, use the latest earlier
            # date on which they are.
            effective_roll = {}
            for outgoing_matkey, last_trade_date in sorted(
                expiries.items(), key=lambda item: item[1]
            ):
                scheduled_date = scheduled_roll(last_trade_date)

                # Outside the data window: nothing to pair, keep the schedule.
                if scheduled_date > latest_data_date or scheduled_date < first_date:
                    effective_roll[outgoing_matkey] = scheduled_date
                    continue

                roll_date = None
                for valuedate in reversed(trading_dates):
                    if valuedate > scheduled_date:
                        continue
                    day = daily_data[valuedate]
                    if outgoing_matkey not in day.index:
                        continue
                    outgoing_row = day.loc[outgoing_matkey]
                    later = day.loc[
                        day["_maturity_date"] > outgoing_row["_maturity_date"]
                    ]
                    if later.empty:
                        continue
                    if pd.isna(outgoing_row["_value"]) or pd.isna(
                        later.iloc[0]["_value"]
                    ):
                        continue
                    roll_date = valuedate
                    break

                if roll_date is None:
                    print(
                        f"{ticker} {data_type} {outgoing_matkey}: "
                        "no earlier date found with both prices; "
                        "using the scheduled roll date without pairing."
                    )
                    roll_date = scheduled_date
                elif roll_date < scheduled_date:
                    print(
                        f"{ticker} {data_type} {outgoing_matkey}: "
                        f"no paired prices on scheduled roll date "
                        f"{scheduled_date:%d-%m-%Y}; using prior date "
                        f"{roll_date:%d-%m-%Y}."
                    )

                effective_roll[outgoing_matkey] = roll_date

            def strip(valuedate: pd.Timestamp, include_rolling: bool = False):
                """Contracts still in the strip on valuedate, nearest first.

                include_rolling=True keeps contracts rolling ON valuedate,
                i.e. the strip as it was just before the roll.
                """
                day = daily_data[valuedate]
                roll_dates = day["_matkey"].map(effective_roll)
                keep = roll_dates >= valuedate if include_rolling else roll_dates > valuedate
                return day.loc[keep].sort_values("_maturity_date")

            # 2. Unadjusted continuous series: Mk on each date is the k-th
            # contract of that date's strip, so all depths shift together
            # when the front contract rolls.
            series = {k: [] for k in range(1, MAX_MSERIES + 1)}
            for valuedate in trading_dates:
                current = strip(valuedate)
                for k in range(1, min(MAX_MSERIES, len(current)) + 1):
                    row = current.iloc[k - 1]
                    if pd.isna(row["_value"]):
                        continue
                    series[k].append(
                        {
                            "_date": valuedate,
                            "valuedate": valuedate.strftime("%d-%m-%Y"),
                            "asof": asof,
                            "type": row["type"],
                            "matkey": row["_matkey"],
                            "mseries": k,
                            "value": float(row["_value"]),
                            "uom": row["uom"],
                        }
                    )

            # 3. Back-adjust: on each roll date, depth k moves from the k-th
            # contract of the old strip to the k-th of the new strip. Their
            # price difference that day is added to all earlier values of Mk.
            roll_dates_in_data = sorted(
                {
                    roll_date
                    for roll_date in effective_roll.values()
                    if first_date < roll_date <= latest_data_date
                    and roll_date in daily_data
                }
            )
            applied_rolls = 0

            for roll_date in roll_dates_in_data:
                old_strip = strip(roll_date, include_rolling=True)
                new_strip = strip(roll_date)
                applied_rolls += 1

                for k in range(1, MAX_MSERIES + 1):
                    if k > len(old_strip) or k > len(new_strip):
                        continue
                    old_row = old_strip.iloc[k - 1]
                    new_row = new_strip.iloc[k - 1]
                    if pd.isna(old_row["_value"]) or pd.isna(new_row["_value"]):
                        print(
                            f"{ticker} {data_type} M{k}: missing price on roll "
                            f"date {roll_date:%d-%m-%Y}; no gap applied."
                        )
                        continue
                    gap = float(new_row["_value"] - old_row["_value"])
                    for record in series[k]:
                        if record["_date"] < roll_date:
                            record["value"] += gap

            result_records = []
            for k in range(1, MAX_MSERIES + 1):
                for record in series[k]:
                    record.pop("_date")
                    record["value"] = round(record["value"], 5)
                    result_records.append(record)

            adjusted = pd.DataFrame(
                result_records,
                columns=STANDARD_COLUMNS,
            )

            if not adjusted.empty:
                adjusted["mseries"] = adjusted["mseries"].astype(int)
                adjusted["value"] = adjusted["value"].astype(float)
                adjusted["_sort_date"] = pd.to_datetime(
                    adjusted["valuedate"],
                    format="%d-%m-%Y",
                )
                adjusted = (
                    adjusted.sort_values(
                        ["_sort_date", "mseries"],
                        ascending=[False, True],
                    )
                    .drop(columns="_sort_date")
                    .reset_index(drop=True)
                )

            output_path = radj_root / filename
            saved_path = save_formatted_parquet(
                adjusted,
                output_path,
                STANDARD_COLUMNS,
            )

            print(
                f"{ticker} {data_type}: saved {len(adjusted):,} rows "
                f"through M{MAX_MSERIES}; applied {applied_rolls} rolls "
                f"to {saved_path}"
            )


if __name__ == "__main__":
    run_roll_adjust()