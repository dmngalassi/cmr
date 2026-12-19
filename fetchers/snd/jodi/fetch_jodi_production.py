from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import json
import os
import re
import time

import pandas as pd
import yaml

from utils.savers import save_guarded_parquet


def run_jodi_production():
    """Fetch JODI primary production and other-sources data and save Parquet."""
    print("Starting JODI production fetch...")
    print("-------------------------------------------------")

    api = "https://www.jodidata.org/api"
    unit = "KBD"
    page_size = 100_000
    months_to_keep = 12
    lookback_months = 36

    script_path = Path(__file__).resolve()
    project_root = next(
        (
            parent
            for parent in script_path.parents
            if (parent / "config" / "jodi.yaml").is_file()
        ),
        None,
    )
    if project_root is None:
        expected_path = script_path.parents[0] / "config" / "jodi.yaml"
        raise FileNotFoundError(
            "Could not locate the project config file by searching parent folders. "
            f"Expected config/jodi.yaml somewhere above {script_path}; "
            f"for example: {expected_path}"
        )

    config_path = project_root / "config" / "jodi.yaml"
    env_path = project_root / ".env"
    output_root = project_root / "data" / "jodi"

    product_files = {
        "CRUDEOIL": "crude_oil",
        "NGL": "ngl",
        "OTHERCRUDE": "other",
        "TOTCRUDE": "total",
    }
    flow_folders = {
        "INDPROD": "production",
        "OSOURCES": "other_sources",
    }

    def read_env_file(path):
        values = {}
        if not path.is_file():
            return values

        for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            line = re.sub(r"^export\s+", "", line)
            match = re.match(r"^(JODI_EMAIL|JODI_PASSWORD)\s*=\s*(.*)$", line)
            if not match:
                continue
            value = match.group(2).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            values[match.group(1)] = value
        return values

    def get_credentials():
        file_values = read_env_file(env_path)
        email = os.environ.get("JODI_EMAIL") or file_values.get("JODI_EMAIL")
        password = os.environ.get("JODI_PASSWORD") or file_values.get("JODI_PASSWORD")
        if not email or not password:
            raise RuntimeError(
                "JODI credentials not found. Set JODI_EMAIL and JODI_PASSWORD "
                "in the process environment or project .env file."
            )
        return email, password

    def load_codes():
        with config_path.open("r", encoding="utf-8") as stream:
            config = yaml.safe_load(stream)
        if not isinstance(config, dict):
            raise ValueError(
                f"JODI config at {config_path} is empty or does not contain a "
                "top-level YAML mapping."
            )
        if "products" not in config or "flows" not in config:
            raise ValueError(
                f"JODI config at {config_path} must have top-level 'products' "
                "and 'flows' mappings."
            )

        products = [
            code
            for code, item in config["products"].items()
            if item.get("table") == "primary" and code in product_files
        ]
        flows = [
            code
            for code, item in config["flows"].items()
            if item.get("table") == "primary" and code in flow_folders
        ]
        missing_products = set(product_files) - set(products)
        missing_flows = set(flow_folders) - set(flows)
        if missing_products or missing_flows:
            raise ValueError(
                "jodi.yaml is missing expected primary codes: "
                f"products={sorted(missing_products)}, flows={sorted(missing_flows)}"
            )
        country_names = config.get("countries", {})
        if not isinstance(country_names, dict):
            raise ValueError("jodi.yaml 'countries' must be a country-code-to-name mapping.")
        return products, flows, country_names

    def get_token(email, password):
        body = urlencode({"username": email, "password": password}).encode("utf-8")
        request = Request(
            api + "/token",
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=60) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise RuntimeError(f"JODI authentication failed (HTTP {exc.code}).") from exc
        except URLError as exc:
            raise RuntimeError(f"Could not reach the JODI API: {exc.reason}") from exc

        token = payload.get("token")
        if not token:
            raise RuntimeError("JODI authentication response did not contain a token.")
        return token

    def request_json(url, token, email, password):
        for attempt in range(2):
            request = Request(
                url,
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/json",
                },
            )
            try:
                with urlopen(request, timeout=120) as response:
                    return json.loads(response.read().decode("utf-8")), token
            except HTTPError as exc:
                if exc.code == 401 and attempt == 0:
                    token = get_token(email, password)
                    continue
                raise RuntimeError(f"JODI data request failed (HTTP {exc.code}).") from exc
            except URLError as exc:
                raise RuntimeError(f"JODI data request failed: {exc.reason}") from exc
        raise RuntimeError("JODI data request failed after renewing authentication.")

    def get_query_window():
        today = datetime.now(timezone.utc).date()
        end_year, end_month = today.year, today.month - 1
        if end_month == 0:
            end_year -= 1
            end_month = 12
        start_year, start_month = end_year, end_month - lookback_months + 1
        while start_month <= 0:
            start_year -= 1
            start_month += 12
        return f"{start_year:04d}-{start_month:02d}", f"{end_year:04d}-{end_month:02d}"

    def fetch_observations(products, flows, email, password):
        date_from, date_to = get_query_window()
        params = {
            "dateFrom": date_from,
            "dateTo": date_to,
            "products": ",".join(products),
            "flows": ",".join(flows),
            "units": unit,
            "pageSize": str(page_size),
            "pageNumber": "1",
        }
        url = api + "/oildata?" + urlencode(params)
        token = get_token(email, password)
        observations = []

        while url:
            payload, token = request_json(url, token, email, password)
            observations.extend(payload.get("data", []))
            meta = payload.get("meta", {})
            url = meta.get("next") if meta.get("hasNext") else None
            if url:
                time.sleep(0.1)
        return observations

    def save_tables(observations, country_names):
        if not observations:
            raise RuntimeError("JODI returned no observations for the requested series.")

        frame = pd.DataFrame(observations)
        required = {"country", "product", "flow", "unit", "date", "quantity"}
        missing = required - set(frame.columns)
        if missing:
            raise RuntimeError(
                f"JODI response is missing expected fields: {sorted(missing)}"
            )

        frame = frame.loc[frame["unit"] == unit].copy()
        if frame.empty:
            raise RuntimeError(f"JODI returned no observations in {unit}.")
        frame["country"] = frame["country"].map(country_names).fillna(frame["country"])

        available_months = sorted(frame["date"].dropna().astype(str).unique())
        months = available_months[-months_to_keep:]
        frame = frame.loc[frame["date"].astype(str).isin(months)]
        all_countries = sorted(
            set(country_names.values())
            | set(frame["country"].dropna().astype(str))
        )

        written = []
        for flow_code, folder in flow_folders.items():
            for product_code, file_stem in product_files.items():
                subset = frame.loc[
                    (frame["flow"] == flow_code) & (frame["product"] == product_code),
                    ["country", "date", "quantity"],
                ]
                table = subset.pivot_table(
                    index="country",
                    columns="date",
                    values="quantity",
                    aggfunc="last",
                )
                table = table.reindex(index=all_countries, columns=months)
                table.index.name = "country_name"
                table.columns.name = "month"

                output_path = output_root / folder / f"{file_stem}.parquet"
                output_path.parent.mkdir(parents=True, exist_ok=True)
                # Wide table: months are the columns, so the guard reads dates from there.
                save_guarded_parquet(table, output_path, dates="columns")
                written.append(str(output_path.relative_to(project_root)))

        return written, months

    print("Fetch JODI production and from-other-sources data...")
    products, flows, country_names = load_codes()
    email, password = get_credentials()
    observations = fetch_observations(products, flows, email, password)

    print("Save country-by-month Parquet tables...")
    written, months = save_tables(observations, country_names)
    first_month = months[0] if months else None
    last_month = months[-1] if months else None

    print("-------------------------------------------------")
    print(
        f"Saved {len(written)} tables for {first_month} to {last_month} "
        f"({len(observations):,} API observations; unit={unit})."
    )
    for path in written:
        print(f"  {path}")
    print("Missing country-month observations remain blank, not zero.")
    print("JODI production fetch completed.")

    return {
        "files": written,
        "first_month": first_month,
        "last_month": last_month,
        "observation_count": len(observations),
        "unit": unit,
    }


if __name__ == "__main__":
    run_jodi_production()
