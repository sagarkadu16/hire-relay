"""Settings that are different on AWS. Each is read when the code loads, so use a new process."""

import json
import os
import subprocess
import sys


def run(code: str, **settings: str) -> str:
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=os.environ | settings,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def test_sign_in_returns_to_the_public_address():
    code = "from ui import app; print(app.REDIRECT_URI, app.HOME_URL, app.COOKIE['secure'])"
    code = "from agent.login import REDIRECT_URI; print(REDIRECT_URI); " + code.replace(
        "app.REDIRECT_URI, ", ""
    )
    assert run(code, PUBLIC_URL="https://example.cloudfront.net").split() == [
        "https://example.cloudfront.net/callback",
        "https://example.cloudfront.net/",
        "True",
    ]


def test_the_google_key_can_be_a_setting():
    code = """
import gspread
from mcp_server import sheets
class Client:
    def set_timeout(self, seconds): pass
    def open_by_key(self, key): return self
    sheet1 = "the sheet"
def from_dict(key, scopes):
    print(key["client_email"])
    return Client()
gspread.service_account_from_dict = from_dict
print(sheets._open())
"""
    key = json.dumps({"client_email": "bot@example.com"})
    assert run(code, GOOGLE_SERVICE_ACCOUNT_JSON=key).splitlines() == [
        "bot@example.com",
        "the sheet",
    ]


def test_a_broken_google_key_is_a_failed_write():
    code = """
from mcp_server import sheets
print(sheets._append([["x"]]).value)
"""
    assert run(code, GOOGLE_SERVICE_ACCOUNT_JSON="not-set") == "failed"
