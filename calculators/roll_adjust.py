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
    "ts26": "ts26.parquet",
}

MAX_MSERIES = 12
ROLL_BUSINESS_DAYS_BEFORE_LTD = 3


def run_roll_adjust():
    """Roll-adjust configured tickers' outright and time-spread data."""
    with (get_config_root() / "expiry.yaml").open(
        encoding="utf-8"
    ) as file:
        expiry_config = yaml.safe_load(file)

    tickers_root = get_tickers_root()
    asof = date.today().strftime("%d-%m-%Y")

    for ticker, ticker_expiries in expiry_config.items():
        print(f"\nRoll-adjusting {ticker}...")

        fixed_root = tickers_root / ticker / "px" / "fixed"
        radj_root = tickers_root / ticker / "px" / "radj"

        for data_type, filename in ROLL_FILES.items():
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

            expiries = {
                str(matkey).zfill(6): pd.Timestamp(expiry).normalize()
                for matkey, expiry in ticker_expiries.items()
            }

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

            # For each maturity, identify the roll date as the third weekday
            # before LTD. If prices for both maturities are unavailable that
            # day, use the latest earlier date where both are available.
            roll_events = {}

            for outgoing_matkey, last_trade_date in expiries.items():
                scheduled_date = pd.Timestamp(last_trade_date).normalize()
                weekdays_counted = 0

                while weekdays_counted < ROLL_BUSINESS_DAYS_BEFORE_LTD:
                    scheduled_date -= pd.Timedelta(days=1)
                    if scheduled_date.weekday() < 5:
                        weekdays_counted += 1

                # This expiry is beyond the data currently available.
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

                    later_maturities = day.loc[
                        day["_maturity_date"]
                        > day.loc[outgoing_matkey, "_maturity_date"]
                    ].sort_values("_maturity_date")

                    if later_maturities.empty:
                        continue

                    incoming_row = later_maturities.iloc[0]
                    incoming_matkey = incoming_row["_matkey"]
                    outgoing_value = day.loc[outgoing_matkey, "_value"]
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

                    # Switch to the incoming maturity on the selected roll
                    # date; apply its price gap to all earlier observations.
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