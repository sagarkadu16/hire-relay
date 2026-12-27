"""Sign in through the browser and get tokens, using the authorization code flow with PKCE.

Try it, with the API and the MCP server running: uv run python -m agent.login
"""

import asyncio
import base64
import hashlib
import os
import secrets
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2
from dotenv import load_dotenv
from mcp import Client
from mcp.client.oauth import BearerAuth

# Where people open the web app. Cognito only sends the browser back to addresses it knows.
PUBLIC_URL = os.environ.get("PUBLIC_URL", "http://localhost:8765")
REDIRECT_URI = f"{PUBLIC_URL}/callback"
LOGIN_TIMEOUT_SECONDS = 300


def make_pkce() -> tuple[str, str]:
    """A secret, and its hash. Cognito sees the hash first, and the secret only at the end."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def authorize_url(domain: str, client_id: str, resource: str, state: str, challenge: str) -> str:
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "scope": f"openid {resource}/read {resource}/write",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": resource,  # makes Cognito set the token's audience to our MCP server
        "prompt": "login",  # always ask, so you can switch between test users
    }
    return f"{domain}/oauth2/authorize?{urlencode(query)}"


def read_code(query: dict[str, list[str]], state: str) -> str:
    """Take the one-time code from the callback, after checking it answers our own request."""
    if not secrets.compare_digest(query.get("state", [""])[0], state):
        raise RuntimeError("Sign-in failed: the reply does not match this login attempt")
    if "code" not in query:
        raise RuntimeError(f"Sign-in failed: {query.get('error', ['no code returned'])[0]}")
    return query["code"][0]


def wait_for_callback(url: str) -> dict[str, list[str]]:
    """Open the login page, then receive one redirect on localhost."""
    received: list[dict[str, list[str]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            address = urlsplit(self.path)
            is_callback = address.path == urlsplit(REDIRECT_URI).path
            if is_callback:
                received.append(parse_qs(address.query))
            self.send_response(200 if is_callback else 404)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"You can close this tab and return to the terminal.")

        def log_message(self, *args: object) -> None:
            pass  # the default log would print the one-time code

    with HTTPServer(("127.0.0.1", urlsplit(REDIRECT_URI).port), Handler) as server:
        server.timeout = 1
        print(f"Opening the browser. If nothing happens, open this address:\n{url}\n")
        webbrowser.open(url)
        deadline = time.monotonic() + LOGIN_TIMEOUT_SECONDS
        while not received and time.monotonic() < deadline:
            server.handle_request()
    if not received:
        raise TimeoutError("Nobody signed in within five minutes")
    return received[0]


def _request_tokens(**data: str) -> dict:
    response = httpx2.post(
        f"{os.environ['COGNITO_DOMAIN']}/oauth2/token",
        data={"client_id": os.environ["COGNITO_CLIENT_ID"], **data},
        timeout=10,
    )
    if response.is_error:
        # Only the status, because the reply could contain details that end up in a log.
        raise RuntimeError(f"Cognito refused the request: HTTP {response.status_code}")
    return response.json()


def exchange_code(code: str, verifier: str) -> dict:
    """Swap the one-time code for access_token, id_token, refresh_token and expires_in."""
    return _request_tokens(
        grant_type="authorization_code",
        code=code,
        redirect_uri=REDIRECT_URI,
        code_verifier=verifier,
    )


def refresh_tokens(refresh_token: str) -> dict:
    """Get a new access token without asking the user to sign in again."""
    return _request_tokens(grant_type="refresh_token", refresh_token=refresh_token)


def logout_url(return_to: str) -> str:
    """Ends Cognito's own login in the browser too, so the next user is asked who they are."""
    query = urlencode({"client_id": os.environ["COGNITO_CLIENT_ID"], "logout_uri": return_to})
    return f"{os.environ['COGNITO_DOMAIN']}/logout?{query}"


def login() -> dict[str, str]:
    """Return Cognito's reply, which includes access_token, id_token and refresh_token."""
    domain, client_id = os.environ["COGNITO_DOMAIN"], os.environ["COGNITO_CLIENT_ID"]
    state = secrets.token_urlsafe(32)
    verifier, challenge = make_pkce()
    url = authorize_url(domain, client_id, os.environ["MCP_SERVER_URL"], state, challenge)
    return exchange_code(read_code(wait_for_callback(url), state), verifier)


async def show_access(tokens: dict[str, str]) -> None:
    """Prove the login works, without printing any token."""
    server_url = os.environ["MCP_SERVER_URL"]
    async with Client(server_url, auth=BearerAuth(tokens["access_token"])) as client:
        result = await client.call_tool("search_candidates", {"placed_within_days": 7})
    if result.is_error:
        print(result.content[0].text)
    else:
        print("Placed in the last 7 days:")
        for person in result.structured_content["candidates"]:
            print(f"  {person['id']:>3}  {person['name']}, {person['job_title']}")

    async with httpx2.AsyncClient(timeout=10) as http:
        headers = {"Authorization": f"Bearer {tokens['id_token']}"}
        response = await http.post(server_url, headers=headers, json={})
    print(f"Same request with the ID token: HTTP {response.status_code} (should be 401)")


if __name__ == "__main__":
    load_dotenv()
    asyncio.run(show_access(login()))
