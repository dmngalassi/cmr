import os
from datetime import date, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from dotenv import load_dotenv

# Load FINZDATA_API_KEY from the .env file in the repo root
load_dotenv()

api_key = os.getenv("FINZDATA_API_KEY")
if not api_key:
    raise RuntimeError("FINZDATA_API_KEY is missing from your .env file.")