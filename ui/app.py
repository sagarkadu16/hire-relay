"""The web app: a chat page, plus sign-in and sign-out. Start the API and MCP server first.

Run: uv run streamlit run ui/app.py
Then open http://localhost:8765
"""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2
import streamlit as st
from dotenv import load_dotenv
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from agent.conversations import saved_state
from agent.login import REDIRECT_URI, authorize_url, logout_url
from shared.tracing import start_tracing
from ui import sessions

load_dotenv()

logger = logging.getLogger(__name__)

HOME_URL = REDIRECT_URI.removesuffix(urlsplit(REDIRECT_URI).path) + "/"
SESSION_COOKIE = "session"
LOGIN_COOKIE = "login_state"
# httponly: scripts in the page cannot read it. lax: other sites cannot use it to post to us.
COOKIE = {"httponly": True, "samesite": "lax", "secure": HOME_URL.startswith("https://")}


def login(request: Request) -> Response:
    state, challenge = sessions.start_login()
    url = authorize_url(
        os.environ["COGNITO_DOMAIN"],
        os.environ["COGNITO_CLIENT_ID"],
        os.environ["MCP_SERVER_URL"],
        state,
        challenge,
    )
    response = RedirectResponse(url, status_code=303)
    response.set_cookie(LOGIN_COOKIE, state, max_age=sessions.LOGIN_SECONDS, **COOKIE)
    return response


def callback(request: Request) -> Response:
    """Cognito sends the browser here after sign-in, with a one-time code."""
    try:
        session_id = sessions.finish_login(
            parse_qs(request.url.query), request.cookies.get(LOGIN_COOKIE, "")
        )
    except (RuntimeError, httpx2.TransportError) as error:
        logger.warning("Sign-in failed: %s", type(error).__name__)
        page = 'Sign-in did not work. <a href="/login">Try again</a>'
        response: Response = HTMLResponse(page, status_code=400)
    else:
        sessions.end_session(request.cookies.get(SESSION_COOKIE))
        response = RedirectResponse(HOME_URL, status_code=303)
        response.set_cookie(SESSION_COOKIE, session_id, max_age=sessions.SESSION_SECONDS, **COOKIE)
    response.delete_cookie(LOGIN_COOKIE)
    return response


def logout(request: Request) -> Response:
    sessions.end_session(request.cookies.get(SESSION_COOKIE))
    response = RedirectResponse(logout_url(HOME_URL), status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response


@asynccontextmanager
async def lifespan(app: st.App):
    start_tracing("web")
    async with saved_state() as checkpointer:
        await checkpointer.setup()  # creates LangGraph's tables if they are missing
    yield


app = st.App(
    Path(__file__).with_name("page.py"),
    lifespan=lifespan,
    routes=[
        Route("/login", login),
        Route("/callback", callback),
        Route("/logout", logout),
    ],
)
