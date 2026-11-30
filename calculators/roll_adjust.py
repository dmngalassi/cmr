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

MAX_MSERIES = 18


def _build_roll_dates(expiries, trading_dates):
    """Find each LTD's third previous observed trading date."""
    if not trading_dates:
        raise ValueError("No trading dates are available to build roll dates.")

    latest_date = max(trading_dates)
    roll_dates = {}

    for matkey, expiry_value in expiries.items():
        ltd = pd.Timestamp(expiry_value).normalize()

        # Avoid assigning a false roll date to distant future expiries when
        # the dataset does not yet contain their nearby trading sessions.
        if ltd > latest_date + pd.Timedelta(days=3):
            continue

        prior_trading_dates = [
            trading_date
            for trading_date in trading_dates
            if trading_date < ltd
        ]

        if len(prior_trading_dates) >= 3:
            roll_dates[matkey] = prior_trading_dates[-3]

    return roll_dates


def _next_maturity_row(day, current_row):
    """Return the next available maturity row for this date."""
    later_rows = day.loc[
        day["_maturity_date"] > current_row["_maturity_date"]
    ].sort_values("_maturity_date")

    if later_rows.empty:
        return None

    return later_rows.iloc[0]


def calculate_roll_adjusted_dataframe(
    fixed_df,
    expiries,
    trading_dates,
    asof,
    max_mseries=MAX_MSERIES,
):
    """Create additive back-adjusted series from a fixed outright/spread file."""
    required_columns = STANDARD_COLUMNS
    missing = [
        column for column in required_columns
        if column not in fixed_df.columns
    ]
    if missing:
        raise ValueError(f"Fixed dataframe is missing columns: {missing}")

    data = fixed_df.copy()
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
    ).astype(float)

    expiry_dates = {
        str(matkey).zfill(6): pd.Timestamp(expiry).normalize()
        for matkey, expiry in expiries.items()
    }
    roll_dates = _build_roll_dates(expiry_dates, trading_dates)

    daily_data = {}
    for valuedate, day in data.groupby("_date", sort=True):
        if day["_matkey"].duplicated().any():
            raise ValueError(
                f"Duplicate matkey rows on {valuedate:%d-%m-%Y}."
            )

        daily_data[pd.Timestamp(valuedate)] = (
            day.sort_values("_maturity_date")
            .set_index("_matkey", drop=False)
        )

    dates = sorted(daily_data)
    if not dates:
        return pd.DataFrame(columns=STANDARD_COLUMNS), 0

    first_date = dates[0]
    first_day = daily_data[first_date]
    records = []
    total_rolls = 0

    available_depths = set(first_day["_mseries"].tolist())
    depths_to_build = [
        depth
        for depth in range(1, max_mseries + 1)
        if depth in available_depths
    ]

    for output_mseries in depths_to_build:
        initial_rows = first_day.loc[
            first_day["_mseries"] == output_mseries
        ]
        if initial_rows.empty:
            continue

        current_row = initial_rows.iloc[0]
        current_matkey = current_row["_matkey"]

        if current_matkey not in expiry_dates:
            raise ValueError(
                f"No expiry date for initial matkey {current_matkey}."
            )

        # If the first available data date is already on or past a roll,
        # start from the next listed maturity. There is no earlier history
        # available to back-adjust in this case.
        while True:
            ltd = expiry_dates[current_matkey]
            scheduled_roll = roll_dates.get(current_matkey)

            if ltd > first_date and (
                scheduled_roll is None or scheduled_roll > first_date
            ):
                break

            next_row = _next_maturity_row(first_day, current_row)
            if next_row is None:
                raise ValueError(
                    f"Cannot initialize mseries {output_mseries}: "
                    f"no later maturity is available after {current_matkey}."
                )

            current_row = next_row
            current_matkey = current_row["_matkey"]

            if current_matkey not in expiry_dates:
                raise ValueError(
                    f"No expiry date for matkey {current_matkey}."
                )

        series_records = []

        for valuedate in dates:
            day = daily_data[valuedate]

            # Roll on the scheduled date, moving one available maturity
            # forward. The same date's old and new values determine the gap.
            while True:
                if current_matkey not in expiry_dates:
                    raise ValueError(
                        f"No expiry date for active matkey {current_matkey}."
                    )

                scheduled_roll = roll_dates.get(current_matkey)
                if scheduled_roll is None or valuedate < scheduled_roll:
                    break

                if current_matkey not in day.index:
                    raise ValueError(
                        f"{current_matkey} is missing on its roll date "
                        f"{valuedate:%d-%m-%Y}."
                    )

                old_row = day.loc[current_matkey]
                next_row = _next_maturity_row(day, old_row)

                if next_row is None:
                    raise ValueError(
                        f"No next maturity is available to roll "
                        f"{current_matkey} on {valuedate:%d-%m-%Y}. "
                        f"Check that the fixed curve has a buffer beyond "
                        f"mseries {max_mseries}."
                    )

                old_value = old_row["_value"]
                new_value = next_row["_value"]

                if pd.isna(old_value) or pd.isna(new_value):
                    raise ValueError(
                        f"Missing old or new value for the "
                        f"{current_matkey} roll on {valuedate:%d-%m-%Y}."
                    )

                adjustment = float(new_value) - float(old_value)

                # Back-adjust all observations before the roll date.
                for previous_record in series_records:
                    previous_record["value"] = round(
                        previous_record["value"] + adjustment,
                        3,
                    )

                current_matkey = next_row["_matkey"]
                total_rolls += 1

            if current_matkey not in day.index:
                # Keep the chain state through dates where that maturity
                # has no observation.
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

        records.extend(series_records)

    result = pd.DataFrame(records, columns=STANDARD_COLUMNS)

    if not result.empty:
        result["mseries"] = result["mseries"].astype(int)
        result["value"] = result["value"].astype(float)

        result = (
            result.assign(
                _sort_date=pd.to_datetime(
                    result["valuedate"],
                    format="%d-%m-%Y",
                )
            )
            .sort_values(
                ["_sort_date", "mseries"],
                ascending=[False, True],
            )
            .drop(columns="_sort_date")
            .reset_index(drop=True)
        )

    return result, total_rolls


def run_roll_adjustment():
    with (get_config_root() / "expiry.yaml").open(
        encoding="utf-8"
    ) as file:
        expiry_calendar = yaml.safe_load(file)

    tickers_root = get_tickers_root()
    asof = date.today().strftime("%d-%m-%Y")

    for ticker, expiries in expiry_calendar.items():
        fixed_path = tickers_root / ticker / "px" / "fixed"
        outright_path = fixed_path / "outright.parquet"

        if not outright_path.exists():
            raise FileNotFoundError(
                f"Fixed outright file not found: {outright_path}"
            )

        outright_df = pd.read_parquet(outright_path)
        trading_dates = sorted(
            pd.to_datetime(
                outright_df["valuedate"],
                format="%d-%m-%Y",
            ).unique()
        )
        trading_dates = [
            pd.Timestamp(trading_date).normalize()
            for trading_date in trading_dates
        ]

        radj_path = tickers_root / ticker / "px" / "radj"

        for type_name, filename in ROLL_FILES.items():
            input_path = fixed_path / filename

            if not input_path.exists():
                raise FileNotFoundError(
                    f"Fixed {type_name} file not found: {input_path}"
                )

            fixed_df = pd.read_parquet(input_path)
            adjusted_df, roll_count = calculate_roll_adjusted_dataframe(
                fixed_df=fixed_df,
                expiries=expiries,
                trading_dates=trading_dates,
                asof=asof,
                max_mseries=MAX_MSERIES,
            )

            output_path = radj_path / filename
            saved_path = save_formatted_parquet(
                adjusted_df,
                output_path,
                STANDARD_COLUMNS,
            )

            print(
                f"{ticker} {type_name}: saved {len(adjusted_df):,} rows "
                f"across up to mseries {MAX_MSERIES}; "
                f"processed {roll_count} rolls to {saved_path}"
            )


if __name__ == "__main__":
    run_roll_adjustment()