import os

import httplib2
from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build

from utils.paths import get_project_root


def get_sheets_service():
    credentials_path = get_project_root() / "google_service_account.json"
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]

    credentials = service_account.Credentials.from_service_account_file(
        credentials_path,
        scopes=scopes,
    )

    return build(
        "sheets",
        "v4",
        http=AuthorizedHttp(credentials, http=httplib2.Http(timeout=180)),
        cache_discovery=False,
    )


def get_sheet_id(env_name: str) -> str:
    """Return a Google Sheet id stored in the repo's .env (never hardcode sheet ids)."""
    load_dotenv(get_project_root() / ".env")
    sheet_id = os.getenv(env_name)
    if not sheet_id:
        raise RuntimeError(f"{env_name} is missing from the repo's .env file.")
    return sheet_id
