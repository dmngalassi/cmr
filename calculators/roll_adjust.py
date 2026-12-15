from datetime import date

import pandas as pd
import yaml

from utils.paths import get_config_root, get_tickers_root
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
}

MAX_MSERIES = 12
ROLL_BUSINESS_DAYS_BEFORE_LTD = 3


def run_roll_adjust(
    px_dir: str = "px",
    tickers: list[str] | None = None,
    files: list[str] | None = None,
    expiries: dict | None = None,
):
    """Roll-adjust primitive futures and configured synthetic spreads.

    Defaults reproduce the daily pipeline (calendars from expiry.yaml).
    px_dir     : price tree to read/write (e.g. "px/eia_historical")
    tickers    : restrict roots and synthetic spreads to this list
    files      : restrict ROLL_FILES keys (e.g. ["outright", "ts12"])
    expiries   : {root: {matkey: last_trade_date}} used instead of
                 expiry.yaml; spread calendars are still built from legs.
    """
    if expiries is None:
        with (get_config_root() / "expiry.yaml").open(encoding="utf-8") as file:
            expiry_config = yaml.safe_load(file)
    else:
        expiry_config = expiries

    roll_files = ROLL_FILES
    if files is not None:
        roll_files = {name: ROLL_FILES[name] for name in files}

    with (get_config_root() / "spreads.yaml").open(encoding="utf-8") as file:
        spreads_config = yaml.safe_load(file)

    tickers_root = get_tickers_root()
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
            if len(legs) != 2:
                raise ValueError(
                    f"{spread_name} must have exactly two legs; found {len(legs)}."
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

    for ticker, expiries in ticker_expiries.items():
        print(f"\nRoll-adjusting {ticker}...")

        fixed_root = tickers_root / ticker / px_dir / "fixed"
        radj_root = tickers_root / ticker / px_dir / "radj"

        for data_type, filename in roll_files.items():
            input_path = fixed_root / filename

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

            latest_data_date = trading_dates[-1]
            roll_events = {}

            # Find the roll date for each maturity: three weekdays before LTD.
            # If a paired observation is unavailable then, use the latest
            # earlier date on which both outgoing and incoming prices exist.
            for outgoing_matkey, last_trade_date in expiries.items():
                scheduled_date = pd.Timestamp(last_trade_date).normalize()
                weekdays_counted = 0

                while weekdays_counted < ROLL_BUSINESS_DAYS_BEFORE_LTD:
                    scheduled_date -= pd.Timedelta(days=1)
                    if scheduled_date.weekday() < 5:
                        weekdays_counted += 1

                if scheduled_date > latest_data_date:
                    continue

                candidate_dates = [
                    valuedate
                    for valuedate in trading_dates
                    if valuedate <= scheduled_date
                    and outgoing_matkey in daily_data[valuedate].index
                ]

                for roll_date in reversed(candidate_dates):
                    day = daily_data[roll_date]

                    outgoing_row = day.loc[outgoing_matkey]
                    later_maturities = day.loc[
                        day["_maturity_date"] > outgoing_row["_maturity_date"]
                    ].sort_values("_maturity_date")

                    if later_maturities.empty:
                        continue

                    incoming_row = later_maturities.iloc[0]
                    incoming_matkey = incoming_row["_matkey"]
                    outgoing_value = outgoing_row["_value"]
                    incoming_value = incoming_row["_value"]

                    if pd.isna(outgoing_value) or pd.isna(incoming_value):
                        continue

                    roll_events[outgoing_matkey] = {
                        "scheduled_date": scheduled_date,
                        "roll_date": roll_date,
                        "incoming_matkey": incoming_matkey,
                        "gap": float(incoming_value - outgoing_value),
                    }

                    if roll_date < scheduled_date:
                        print(
                            f"{ticker} {data_type} {outgoing_matkey}: "
                            f"no paired prices on scheduled roll date "
                            f"{scheduled_date:%d-%m-%Y}; using prior date "
                            f"{roll_date:%d-%m-%Y}."
                        )
                    break

                if outgoing_matkey not in roll_events:
                    print(
                        f"{ticker} {data_type} {outgoing_matkey}: "
                        "no earlier date found with both prices; "
                        "roll event skipped."
                    )

            first_date = trading_dates[0]
            first_day = daily_data[first_date]
            result_records = []
            applied_rolls = 0

            # Build each continuous curve depth separately, through M12.
            for output_mseries in range(1, MAX_MSERIES + 1):
                starting_rows = first_day.loc[
                    first_day["_mseries"] == output_mseries
                ]

                if starting_rows.empty:
                    continue

                current_matkey = starting_rows.iloc[0]["_matkey"]
                series_records = []

                for valuedate in trading_dates:
                    day = daily_data[valuedate]
                    event = roll_events.get(current_matkey)

                    # Switch to the incoming maturity on the roll date, and
                    # apply its price gap to all earlier observations.
                    if event and valuedate == event["roll_date"]:
                        for record in series_records:
                            record["value"] = round(
                                record["value"] + event["gap"],
                                3,
                            )

                        current_matkey = event["incoming_matkey"]
                        applied_rolls += 1

                    if current_matkey not in day.index:
                        continue

                    active_row = day.loc[current_matkey]
                    active_value = active_row["_value"]

                    if pd.isna(active_value):
                        continue

                    series_records.append(
                        {
                            "valuedate": valuedate.strftime("%d-%m-%Y"),
                            "asof": asof,
                            "type": active_row["type"],
                            "matkey": current_matkey,
                            "mseries": output_mseries,
                            "value": round(float(active_value), 3),
                            "uom": active_row["uom"],
                        }
                    )

                result_records.extend(series_records)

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