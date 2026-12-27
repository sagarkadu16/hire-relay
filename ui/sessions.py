"""Who is signed in. The browser gets a random ID in a cookie, and the tokens stay here.

This lives in memory, so restarting the app signs everyone out. Conversations are not affected,
because they are in Postgres.
"""

import secrets
import threading
import time
from dataclasses import dataclass, field

from agent.login import exchange_code, make_pkce, read_code, refresh_tokens

LOGIN_SECONDS = 600  # time allowed to finish signing in
SESSION_SECONDS = 24 * 3600  # Cognito's refresh tokens last one day
REFRESH_EARLY_SECONDS = 300  # so a token does not expire in the middle of an answer


@dataclass
class Session:
    # repr=False keeps tokens out of logs and error messages.
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: float
    created_at: float
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


_sessions: dict[str, Session] = {}
_logins: dict[str, tuple[str, float]] = {}  # state -> PKCE secret and start time


def start_login() -> tuple[str, str]:
    """Return a new state and PKCE challenge, and remember the secret behind them."""
    now = time.time()
    for state, (_, started) in list(_logins.items()):
        if now - started > LOGIN_SECONDS:
            _logins.pop(state, None)
    state = secrets.token_urlsafe(32)
    verifier, challenge = make_pkce()
    _logins[state] = (verifier, now)
    return state, challenge


def finish_login(query: dict[str, list[str]], state: str) -> str:
    """Check Cognito's reply, get the tokens and return a new session ID.

    state comes from the browser's cookie, which proves this browser started the login.
    """
    verifier, started = _logins.pop(state, ("", 0.0))  # each login works once
    if time.time() - started > LOGIN_SECONDS:
        raise RuntimeError("Sign-in failed: it took too long or was not started here")
    tokens = exchange_code(read_code(query, state), verifier)

    now = time.time()
    for old_id, session in list(_sessions.items()):
        if now - session.created_at > SESSION_SECONDS:
            _sessions.pop(old_id, None)
    session_id = secrets.token_urlsafe(32)
    _sessions[session_id] = Session(
        access_token=tokens["access_token"],
        refresh_token=tokens["refresh_token"],
        expires_at=now + tokens["expires_in"],
        created_at=now,
    )
    return session_id


def end_session(session_id: str | None) -> None:
    _sessions.pop(session_id or "", None)


def access_token_for(session_id: str | None) -> str | None:
    """A token that is still valid for a few minutes, or None if the user must sign in."""
    session = _sessions.get(session_id or "")
    if session is None:
        return None
    with session.lock:  # two tabs should not both refresh
        if session.expires_at - time.time() < REFRESH_EARLY_SECONDS:
            try:
                tokens = refresh_tokens(session.refresh_token)
            except RuntimeError:  # Cognito said no, so only a new sign-in can help
                end_session(session_id)
                return None
            session.access_token = tokens["access_token"]
            session.refresh_token = tokens.get("refresh_token", session.refresh_token)
            session.expires_at = time.time() + tokens["expires_in"]
        return session.access_token
