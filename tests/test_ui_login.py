"""Sign-in and sign-out routes, with a fake Cognito token endpoint."""

import time
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from ui import app as web
from ui import sessions


@pytest.fixture
def cognito(monkeypatch):
    sessions._sessions.clear()
    sessions._logins.clear()
    calls = []

    def exchange(code, verifier):
        calls.append((code, verifier))
        return {"access_token": "access-1", "refresh_token": "refresh-1", "expires_in": 3600}

    monkeypatch.setattr(sessions, "exchange_code", exchange)
    return calls


@pytest.fixture
def browser(cognito):
    return new_browser()


def new_browser():
    app = Starlette(routes=web.app._user_routes)
    return TestClient(app, base_url="http://localhost:8765", follow_redirects=False)


def begin(browser):
    response = browser.get("/login")
    assert response.status_code == 303
    return parse_qs(urlsplit(response.headers["location"]).query)["state"][0]


def test_sign_in_gives_the_browser_only_a_random_id(browser, cognito):
    state = begin(browser)
    response = browser.get(f"/callback?code=abc&state={state}")
    assert response.headers["location"] == "http://localhost:8765/"
    assert cognito[0][0] == "abc" and len(cognito[0][1]) >= 43
    cookie = next(c for c in response.headers.get_list("set-cookie") if c.startswith("session="))
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert "access-1" not in str(response.headers)
    assert sessions.access_token_for(browser.cookies["session"]) == "access-1"


def test_login_started_in_another_browser_is_refused(browser, cognito):
    """Otherwise an attacker could sign a victim in to the attacker's account."""
    state = begin(new_browser())
    assert browser.get(f"/callback?code=abc&state={state}").status_code == 400
    begin(browser)
    assert browser.get(f"/callback?code=abc&state={state}").status_code == 400
    assert cognito == [] and sessions._sessions == {}


def test_login_works_only_once(browser):
    state = begin(browser)
    browser.get(f"/callback?code=abc&state={state}")
    browser.cookies.set("login_state", state)
    assert browser.get(f"/callback?code=abc&state={state}").status_code == 400


def test_refused_sign_in_shows_no_details(browser):
    state = begin(browser)
    response = browser.get(f"/callback?error=<script>&state={state}")
    assert response.status_code == 400
    assert "script" not in response.text


def test_sign_out_forgets_the_tokens(browser):
    state = begin(browser)
    browser.get(f"/callback?code=abc&state={state}")
    session_id = browser.cookies["session"]
    response = browser.get("/logout")
    assert response.headers["location"].startswith("https://login.example.com/logout?")
    assert sessions.access_token_for(session_id) is None
    assert "session" not in browser.cookies


def signed_in_session(expires_in):
    now = time.time()
    sessions._sessions["id"] = sessions.Session("access-1", "refresh-1", now + expires_in, now)


def test_token_is_refreshed_before_it_expires(cognito, monkeypatch):
    refreshed = []

    def refresh(token):
        refreshed.append(token)
        return {"access_token": "access-2", "expires_in": 3600}

    monkeypatch.setattr(sessions, "refresh_tokens", refresh)
    signed_in_session(expires_in=60)
    assert sessions.access_token_for("id") == "access-2"
    assert sessions.access_token_for("id") == "access-2"
    assert refreshed == ["refresh-1"]


def test_refused_refresh_means_signing_in_again(cognito, monkeypatch):
    def refused(token):
        raise RuntimeError("HTTP 400")

    monkeypatch.setattr(sessions, "refresh_tokens", refused)
    signed_in_session(expires_in=60)
    assert sessions.access_token_for("id") is None
    assert sessions._sessions == {}


@pytest.mark.parametrize("session_id", [None, "", "guess"])
def test_unknown_session_is_signed_out(cognito, session_id):
    assert sessions.access_token_for(session_id) is None


def test_tokens_do_not_appear_when_a_session_is_printed():
    signed_in_session(expires_in=3600)
    assert "access-1" not in repr(sessions._sessions["id"])
