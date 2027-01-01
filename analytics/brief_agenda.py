"""Next events of the Morning Brief page. Fixed dates come from config/brief.yaml, the EIA weekly date from a rule."""

import holidays
import pandas as pd

NY, ROME = "America/New_York", "Europe/Rome"


def run_agenda(cfg: dict, now: pd.Timestamp | None = None) -> tuple[pd.DataFrame, list[str]]:
    """Return (next events: when, name, has_time; series with no date left). cfg: block `agenda` of brief.yaml."""
    now = pd.Timestamp.now(tz=NY) if now is None else now.tz_convert(NY)
    rows, finished = [eia_weekly(cfg["eia_weekly"], now)], []
    for event in cfg["events"]:
        has_time = event["time"] is not None
        # an event without a time stays on the list for its whole day
        days = [pd.Timestamp(f"{day} {event['time'] or '23:59'}", tz=NY) for day in event["dates"]]
        ahead = [day for day in days if day >= now]
        rows += [(day, event["name"], has_time) for day in ahead]
        if not ahead:
            finished.append(event["name"])
    table = pd.DataFrame(rows, columns=["when", "name", "has_time"]).sort_values("when")
    return table.head(int(cfg["show"])).reset_index(drop=True), finished


def eia_weekly(spec: dict, now: pd.Timestamp) -> tuple:
    """Next weekly report: Wednesday 10:30 New York, Thursday 12:00 if Monday-Wednesday has a US federal holiday.

    Example: week of Monday 18-01-2027 (Martin Luther King Day) -> Thursday 21-01-2027.
    """
    monday = now.tz_localize(None).normalize() - pd.Timedelta(days=now.dayofweek)
    for week in range(3):
        start = monday + pd.Timedelta(weeks=week)
        closed = holidays.US(years=[start.year, start.year + 1])
        late = any((start + pd.Timedelta(days=d)).date() in closed for d in range(3))
        day = start + pd.Timedelta(days=3 if late else 2)
        when = pd.Timestamp(f"{day:%Y-%m-%d} {spec['holiday_time' if late else 'time']}", tz=NY)
        if when >= now:
            return when, spec["name"], True
    raise ValueError("No EIA weekly date found in the next three weeks.")
