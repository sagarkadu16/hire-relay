"""Adds rows to one Google Sheet, as a service account that can open only what we share with it."""

import asyncio
import json
import logging
import os
from collections.abc import Sequence

import gspread
from dotenv import load_dotenv
from google.auth.exceptions import GoogleAuthError
from gspread.exceptions import APIError, GSpreadException
from gspread.utils import InsertDataOption, ValueInputOption
from requests.exceptions import RequestException

from mcp_server.db import WriteStatus

load_dotenv()

logger = logging.getLogger(__name__)

# The key itself on AWS, where secrets arrive as settings. A path to the key file elsewhere.
KEY_JSON = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
KEY_FILE = None if KEY_JSON else os.environ["GOOGLE_SERVICE_ACCOUNT_FILE"]
SHEET_ID = os.environ["TRACKING_SHEET_ID"]
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]  # not Drive, which we do not need
TIMEOUT_SECONDS = 10
CHECK_DELAYS = (0, 1, 3)  # a slow write may appear a moment after we stop waiting for it

# Columns: candidate ID, name, job title, placed date, request key
KEY_COLUMN = 5
Row = Sequence[str | int]

# OSError covers a missing key file, a sheet that is not shared with us, and network errors.
# ValueError covers a key that is not valid.
GOOGLE_ERRORS = (GSpreadException, GoogleAuthError, OSError, ValueError)


def _open() -> gspread.Worksheet:
    # A new client each time, because its connection is not safe to share between threads.
    if KEY_JSON:
        client = gspread.service_account_from_dict(json.loads(KEY_JSON), scopes=SCOPES)
    else:
        client = gspread.service_account(filename=KEY_FILE, scopes=SCOPES)
    client.set_timeout(TIMEOUT_SECONDS)
    return client.open_by_key(SHEET_ID).sheet1


def _append(rows: list[Row]) -> WriteStatus:
    try:
        sheet = _open()
    except GOOGLE_ERRORS as error:
        logger.error("Could not open the sheet (%s)", type(error).__name__)
        return WriteStatus.FAILED  # we had not tried to write yet

    try:
        sheet.append_rows(
            rows,
            # Raw stores text as it is. Otherwise a name such as =IMPORTDATA(...) would run.
            value_input_option=ValueInputOption.raw,
            insert_data_option=InsertDataOption.insert_rows,
        )
    except APIError as error:
        code = error.response.status_code
        logger.error("Google replied HTTP %s", code)
        return WriteStatus.UNKNOWN if code >= 500 else WriteStatus.FAILED
    except (RequestException, GoogleAuthError) as error:
        logger.error("Rows may have been added (%s)", type(error).__name__)
        return WriteStatus.UNKNOWN
    return WriteStatus.SENT


async def add_rows(rows: list[Row]) -> WriteStatus:
    """Add all the rows in one request, and never retry it."""
    return await asyncio.to_thread(_append, rows)


async def has_key(key: str) -> bool:
    """Whether rows with this request key are in the sheet.

    False only means "not there now". The write could still arrive, so it is not safe to resend.
    """
    for delay in CHECK_DELAYS:
        await asyncio.sleep(delay)
        try:
            found = await asyncio.to_thread(lambda: key in _open().col_values(KEY_COLUMN))
        except GOOGLE_ERRORS as error:
            logger.warning("Could not check the sheet (%s)", type(error).__name__)
        else:
            if found:
                return True
    return False
