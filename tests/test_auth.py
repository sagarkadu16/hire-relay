"""Login and permissions, over real HTTP. Tokens are signed with a key made for this run.

The app has no setting that accepts this key: only these tests swap the key list.
"""

import asyncio
import json
import threading
import time

import httpx2
import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import Client
from mcp.client.oauth import BearerAuth

from mcp_server import server
from mcp_server.auth import READ_SCOPE as READ
from mcp_server.auth import WRITE_SCOPE as WRITE
from mcp_server.auth import require_writer

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC_KEY = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
KEY_LIST = {"keys": [PUBLIC_KEY | {"kid": "test", "use": "sig", "alg": "RS256"}]}


def make_token(*groups, key=KEY, algorithm="RS256", kid="test", without=(), **changes):
    now = int(time.time())
    claims = {
        "sub": "user-" + "-".join(groups),
        "iss": server.token_verifier.issuer,
        "client_id": "test-client",
        "aud": server.SERVER_URL,
        "token_use": "access",
        "scope": f"openid {READ} {WRITE}",
        "cognito:groups": list(groups),
        "iat": now,
        "exp": now + 300,
    } | changes
    for name in without:
        del claims[name]
    return jwt.encode(claims, key, algorithm=algorithm, headers={"kid": kid})


@pytest.fixture(scope="module")
def url():
    """The real server on a free port, plus a write tool, because real ones arrive in Phase 5."""

    @server.mcp.tool()
    def write_probe() -> str:
        """Test only."""
        return f"written by {require_writer().company_id}"

    async def fake_api_get(path, company_id, params=None):
        await asyncio.sleep(0.01)  # let simultaneous requests overlap
        return [
            {
                "id": 1,
                "name": company_id,
                "status": "new",
                "job_title": "Engineer",
                "placed_date": None,
            }
        ]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(server.token_verifier.keys, "fetch_data", lambda: KEY_LIST)
        patch.setattr(server, "api_get", fake_api_get)
        app = server.mcp.streamable_http_app(stateless_http=True)
        http = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
        thread = threading.Thread(target=http.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not http.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert http.started
        port = http.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}/mcp"
        http.should_exit = True
        thread.join(10)
        server.mcp.remove_tool("write_probe")


def status_for(url, token, **headers):
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return httpx2.post(url, headers=headers, json={}).status_code


async def call(url, token, tool):
    async with Client(url, auth=BearerAuth(token)) as client:
        return await client.call_tool(tool, {})


BAD_TOKENS = {
    "none sent": lambda: None,
    "not a token": lambda: "garbage",
    "signed by someone else": lambda: make_token("company-acme", key=OTHER_KEY),
    "unknown key": lambda: make_token("company-acme", kid="other"),
    "unsigned": lambda: make_token("company-acme", key=None, algorithm="none"),
    "expired": lambda: make_token("company-acme", exp=int(time.time()) - 60),
    "never expires": lambda: make_token("company-acme", without=["exp"]),
    "another user pool": lambda: make_token("company-acme", iss="https://evil.example.com"),
    "another app": lambda: make_token("company-acme", client_id="other-client"),
    "another server": lambda: make_token("company-acme", aud="https://other.example.com/mcp"),
    "no audience": lambda: make_token("company-acme", without=["aud"]),
    # A real ID token has the app as its audience and no client_id. Both kinds are refused.
    "ID token": lambda: make_token(
        "company-acme", token_use="id", aud="test-client", without=["client_id", "scope"]
    ),
    "ID token that is otherwise valid": lambda: make_token("company-acme", token_use="id"),
}


@pytest.mark.parametrize("make", BAD_TOKENS.values(), ids=BAD_TOKENS.keys())
def test_bad_tokens_get_401(url, make):
    assert status_for(url, make()) == 401


def test_a_valid_token_gets_past_login(url):
    # The empty body is refused later as a bad request, so any 401 above is about the token.
    assert status_for(url, make_token("company-acme")) not in (401, 403)


def test_missing_read_scope_gets_403(url):
    assert status_for(url, make_token("company-acme", scope="openid")) == 403


@pytest.mark.parametrize("company", ["acme", "globex"])
async def test_company_comes_from_the_token(url, company):
    result = await call(url, make_token("viewer", f"company-{company}"), "search_candidates")
    assert [row["name"] for row in result.structured_content["candidates"]] == [company]


async def test_simultaneous_users_never_mix(url):
    companies = ["acme", "globex"] * 10
    results = await asyncio.gather(
        *(call(url, make_token(f"company-{name}"), "search_candidates") for name in companies)
    )
    seen = [result.structured_content["candidates"][0]["name"] for result in results]
    assert seen == companies


@pytest.mark.parametrize(
    "groups", [["recruiter"], ["company-acme", "company-globex"], ["company-"]]
)
async def test_exactly_one_company_is_required(url, groups):
    result = await call(url, make_token(*groups), "search_candidates")
    assert result.is_error
    assert "exactly one company" in result.content[0].text


async def test_user_with_no_groups_is_refused(url):
    token = make_token(without=["cognito:groups"])
    assert (await call(url, token, "search_candidates")).is_error


async def test_recruiter_with_write_scope_may_write(url):
    result = await call(url, make_token("recruiter", "company-acme"), "write_probe")
    assert result.content[0].text == "written by acme"


@pytest.mark.parametrize(
    ("group", "scope"),
    [("viewer", f"{READ} {WRITE}"), ("recruiter", READ)],
    ids=["viewer with the write scope", "recruiter without the write scope"],
)
async def test_writing_needs_both_group_and_scope(url, group, scope):
    result = await call(url, make_token(group, "company-acme", scope=scope), "write_probe")
    assert result.is_error
    assert "may only read" in result.content[0].text
