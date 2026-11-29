from pathlib import Path


def get_project_root() -> Path:
    """Return the repository root."""
    return Path(__file__).resolve().parents[1]


def get_data_root() -> Path:
    """Return the root data folder."""
    return get_project_root() / "data"


def get_tickers_root() -> Path:
    """Return the root folder for ticker data."""
    return get_data_root() / "tickers"


def get_utils_root() -> Path:
    """Return the root utils folder"""
    return get_project_root() / "utils"

def get_config_root() -> Path:
    """Return the root config folder"""
    return get_project_root() / "config"