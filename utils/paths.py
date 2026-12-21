from pathlib import Path


# Price sources -> where their ticker trees live under data/ and the px
# sub-folder inside each ticker. Keys are the source names used everywhere
# else (data/sst/<source>/, data/models/<model>/<source>/, dashboard).
# Migration (IMP-012): flip one entry per step, old data/tickers untouched.
#   step 2: eia_historical -> ("eia", "tickers"), "px"  (done)
#   step 4: live           -> ("finzdata", "tickers"), "px"  (done)
# Prices tree, step 1 (21-12-2026): copies in data/prices/{live,historical}; old
# data/finzdata/tickers and data/barchart/tickers untouched (delete by hand later).
PRICE_SOURCES = {
    "live": {"root": ("prices", "live"), "px": "px"},                  # finzdata, prices step 1
    "historical": {"root": ("prices", "historical"), "px": "px"},      # Barchart history, prices step 1
    "eia_historical": {"root": ("eia", "tickers"), "px": "px"},          # migrated 21-12-2026
    "barchart": {"root": ("prices", "historical"), "px": "px"},        # alias of historical until step 4
}
DEFAULT_SOURCE = "live"


def get_project_root() -> Path:
    """Return the repository root."""
    return Path(__file__).resolve().parents[1]

def get_data_root() -> Path:
    """Return the root data folder."""
    return get_project_root() / "data"

def check_source(source: str) -> str:
    """Raise if `source` is not a configured price source; return it."""
    if source not in PRICE_SOURCES:
        raise ValueError(
            f"Unknown price source '{source}'. Choose from {list(PRICE_SOURCES)}."
        )
    return source

def get_tickers_root(source: str = DEFAULT_SOURCE) -> Path:
    """Return the ticker tree root of a price source (default: live/finzdata)."""
    return get_data_root().joinpath(*PRICE_SOURCES[check_source(source)]["root"])

def get_px_root(ticker: str, source: str = DEFAULT_SOURCE) -> Path:
    """Return data/<...>/tickers/<ticker>/<px> for a price source."""
    return get_tickers_root(source) / ticker / PRICE_SOURCES[source]["px"]

def get_utils_root() -> Path:
    """Return the root utils folder"""
    return get_project_root() / "utils"

def get_config_root() -> Path:
    """Return the root config folder"""
    return get_project_root() / "config"