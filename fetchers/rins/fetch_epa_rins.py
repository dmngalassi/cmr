# fetchers/rins/fetch_epa_rins.py
"""EPA EMTS RIN prices (IMP-022): separated-RIN volume-weighted prices by transfer date.

Source: the Qlik app behind https://www.epa.gov/fuels-registration-reporting-and-compliance-help/rin-trades-and-price-information
        (edap.epa.gov, table "RIN Price", no download button). Full history 2010→ (~3 weeks lag) every pull.
Output: data/rins/epa/raw.parquet  one row per transfer_date × d_code × rin_year × qap_type
        Re-downloadable + EPA revises recent weeks, so it is replaced through save_guarded_parquet
        (refuses a pull that ends earlier or has < 90% of the stored rows).
Needs : websocket-client (requirements.txt).
"""

import http.cookiejar
import json
import urllib.request

import pandas as pd
import websocket

from utils.paths import get_data_root
from utils.savers import save_guarded_parquet

APP_ID = "73b2b6a5-70c6-4820-b3fa-186ac094f10d"
BASE = "https://edap.epa.gov/public"
WS_URL = f"wss://edap.epa.gov/public/app/{APP_ID}"
FIELDS = {                         # Qlik field -> our column
    "Price_Transfer_date": "transfer_date",
    "Price_FUEL_CD": "d_code",
    "Price_RIN_YEAR": "rin_year",
    "Price_QAP_SERVICE_TYPE_CD": "qap_type",
    "Price_VWA_PRICE": "vwa_price",
    "Price_TOTAL_RINS": "total_rins",
}
PAGE_ROWS = 1500                   # Qlik caps one page at 10,000 cells


def get_epa_rin_raw_path():
    return get_data_root() / "rins" / "epa" / "raw.parquet"


def _session_cookie() -> str:
    """Open the public sheet once to get the Qlik session cookie (some servers need it)."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", "Mozilla/5.0 (cmr-data)")]
    opener.open(f"{BASE}/single/?appid={APP_ID}&opt=nointeraction", timeout=60).read()
    return "; ".join(f"{c.name}={c.value}" for c in jar)


class _Engine:
    """Minimal Qlik engine JSON-RPC client."""

    def __init__(self) -> None:
        self.ws = websocket.create_connection(
            WS_URL, timeout=60, origin="https://edap.epa.gov",
            header=["User-Agent: Mozilla/5.0 (cmr-data)"], cookie=_session_cookie())
        self._id = 0

    def call(self, handle: int, method: str, params: list) -> dict:
        self._id += 1
        self.ws.send(json.dumps({"jsonrpc": "2.0", "id": self._id, "handle": handle,
                                 "method": method, "params": params}))
        while True:                                   # skip notifications (no matching id)
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self._id:
                if "error" in msg:
                    raise RuntimeError(f"Qlik {method}: {msg['error']}")
                return msg["result"]

    def close(self) -> None:
        self.ws.close()


def fetch_epa_rin_prices() -> pd.DataFrame:
    """Download the whole RIN Price table as a DataFrame (typed, sorted)."""
    eng = _Engine()
    try:
        doc = eng.call(-1, "OpenDoc", [APP_ID])["qReturn"]["qHandle"]
        cube = {"qInfo": {"qType": "cmr_rins"}, "qHyperCubeDef": {
            "qDimensions": [{"qDef": {"qFieldDefs": [f]}, "qNullSuppression": False} for f in FIELDS],
            "qMeasures": [], "qInitialDataFetch": []}}
        obj = eng.call(doc, "CreateSessionObject", [cube])["qReturn"]["qHandle"]
        n_rows = eng.call(obj, "GetLayout", [])["qLayout"]["qHyperCube"]["qSize"]["qcy"]
        rows = []
        for top in range(0, n_rows, PAGE_ROWS):
            page = eng.call(obj, "GetHyperCubeData", ["/qHyperCubeDef", [
                {"qTop": top, "qLeft": 0, "qWidth": len(FIELDS), "qHeight": PAGE_ROWS}]])
            # date as text (YYYY-MM-DD), everything else as Qlik's number (avoids "1,234" / "$" formats)
            rows += [[r[0].get("qText")] + [c.get("qNum") for c in r[1:]]
                     for r in page["qDataPages"][0]["qMatrix"]]
    finally:
        eng.close()

    df = pd.DataFrame(rows, columns=list(FIELDS.values()))
    df["transfer_date"] = pd.to_datetime(df["transfer_date"])
    for col in ["d_code", "rin_year", "qap_type"]:
        df[col] = pd.to_numeric(df[col]).astype(int)
    df["vwa_price"] = pd.to_numeric(df["vwa_price"]).round(6)
    df["total_rins"] = pd.to_numeric(df["total_rins"]).astype("int64")
    if len(df) != n_rows:
        raise ValueError(f"EPA RIN pull incomplete: {len(df)}/{n_rows} rows")
    return df.sort_values(["transfer_date", "d_code", "rin_year", "qap_type"], ignore_index=True)


def run_fetch_epa_rins() -> str:
    """Pull EPA RIN prices and replace data/rins/epa/raw.parquet if the pull is not worse."""
    df = fetch_epa_rin_prices()
    status = save_guarded_parquet(df.set_index("transfer_date"), get_epa_rin_raw_path(), dates="index")
    print(f"EPA RINs: {len(df):,} rows, {df['transfer_date'].min():%d-%m-%Y} → "
          f"{df['transfer_date'].max():%d-%m-%Y} | raw.parquet {status}")
    return status


if __name__ == "__main__":
    run_fetch_epa_rins()
