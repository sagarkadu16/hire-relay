"""MCP read tools, called through the in-memory client with a fake API behind them.

The in-memory client skips HTTP login, so these tests set the signed-in user directly.
test_auth.py covers login itself.
"""

import functools
import json

import httpx2
import pytest
from mcp import Client
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken

from api.models import CandidateStatus as ApiStatus
from mcp_server import api_client
from mcp_server.models import CandidateStatus
from mcp_server.server import mcp

WRITE_TOOLS = {"send_slack_message", "add_to_tracking_sheet"}

PRIYA = {
    "id": 1,
    "name": "Priya Nair",
    "status": "placed",
    "job_title": "Backend Engineer",
    "placed_date": "2026-01-05",
}


class FakeApi:
    """Answers with each reply in turn, repeating the last, and records every request."""

    def __init__(self):
        self.requests = []
        self.replies = [httpx2.Response(200, json=[])]

    def __call__(self, request):
        self.requests.append(request)
        reply = self.replies[min(len(self.requests), len(self.replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def api(monkeypatch):
    fake = FakeApi()
    client = functools.partial(httpx2.AsyncClient, transport=httpx2.MockTransport(fake))
    monkeypatch.setattr(api_client.httpx2, "AsyncClient", client)
    monkeypatch.setattr(api_client, "RETRY_DELAYS", (0, 0))  # still two retries, without waiting
    return fake


ACME_USER = AccessToken(
    token="unused",
    client_id="test-client",
    scopes=["http://localhost:9000/mcp/read"],
    subject="user-1",
    claims={"cognito:groups": ["viewer", "company-acme"]},
)


async def call(tool, **arguments):
    signed_in = auth_context_var.set(AuthenticatedUser(ACME_USER))
    try:
        async with Client(mcp) as client:
            return await client.call_tool(tool, arguments)
    finally:
        auth_context_var.reset(signed_in)


async def test_read_tools_are_marked_and_take_no_secrets():
    async with Client(mcp) as client:
        listed = (await client.list_tools()).tools
    tools = [tool for tool in listed if tool.name not in WRITE_TOOLS]
    inputs = {tool.name: set(tool.input_schema["properties"]) for tool in tools}
    assert inputs == {
        "search_candidates": {"status", "placed_within_days", "limit"},
        "get_candidate": {"candidate_id"},
        "search_templates": {"query"},
    }
    assert all(tool.annotations.read_only_hint for tool in tools)


async def test_search_sends_filters_key_and_company(api):
    api.replies = [httpx2.Response(200, json=[PRIYA])]
    result = await call("search_candidates", placed_within_days=7)

    assert result.structured_content == {"candidates": [PRIYA]}
    [request] = api.requests
    assert request.url.path == "/candidates"
    assert dict(request.url.params) == {"placed_within_days": "7", "limit": "20"}
    assert request.headers["X-Service-Key"] == "test-service-key"
    assert request.headers["X-Company-ID"] == "acme"


async def test_no_signed_in_user_means_no_data(api):
    async with Client(mcp) as client:
        result = await client.call_tool("search_candidates", {})
    assert result.is_error
    assert "Sign-in is required" in result.content[0].text
    assert api.requests == []


async def test_no_matches_is_an_empty_list_not_an_error(api):
    result = await call("search_candidates")
    assert not result.is_error
    assert result.structured_content == {"candidates": []}


@pytest.mark.parametrize("arguments", [{"status": "hired"}, {"limit": 21}])
async def test_bad_arguments_never_reach_the_api(api, arguments):
    assert (await call("search_candidates", **arguments)).is_error
    assert api.requests == []


async def test_get_candidate_includes_notes(api):
    api.replies = [httpx2.Response(200, json=PRIYA | {"notes": "Likes mornings."})]
    result = await call("get_candidate", candidate_id=1)
    assert result.structured_content["notes"] == "Likes mornings."


async def test_unknown_candidate_tells_the_model_what_to_do(api):
    api.replies = [httpx2.Response(404)]
    result = await call("get_candidate", candidate_id=16)
    assert result.is_error
    assert "No candidate has ID 16. Use search_candidates" in result.content[0].text
    assert len(api.requests) == 1  # a 404 is not retried


async def test_search_templates_returns_every_match(api):
    templates = [{"id": 1, "name": "A", "body": "x"}, {"id": 2, "name": "B", "body": "y"}]
    api.replies = [httpx2.Response(200, json=templates)]
    result = await call("search_templates", query="check-in")
    assert result.structured_content == {"templates": templates}
    assert dict(api.requests[0].url.params) == {"query": "check-in"}


@pytest.mark.parametrize("failure", [httpx2.Response(503), httpx2.ReadTimeout("slow")])
async def test_read_recovers_from_two_temporary_failures(api, failure):
    api.replies = [failure, failure, httpx2.Response(200, json=[PRIYA])]
    result = await call("search_candidates")
    assert not result.is_error
    assert len(api.requests) == 3


@pytest.mark.parametrize("failure", [httpx2.Response(503), httpx2.ConnectError("secret-host")])
async def test_api_down_gives_a_clean_error_after_two_retries(api, failure):
    api.replies = [failure]
    result = await call("search_candidates")
    assert result.is_error
    assert "The recruiting service is not responding" in result.content[0].text
    assert "secret-host" not in result.content[0].text
    assert len(api.requests) == 3


async def test_our_own_faults_stay_hidden_from_the_model(api):
    api.replies = [httpx2.Response(401, text="Invalid service key")]
    result = await call("get_candidate", candidate_id=1)
    assert result.is_error
    assert result.content[0].text == "Error executing tool get_candidate"


async def test_statuses_resource_matches_the_api():
    async with Client(mcp) as client:
        result = await client.read_resource("recruiting://statuses")
    assert json.loads(result.contents[0].text) == [status.value for status in ApiStatus]
    assert [*CandidateStatus] == [*ApiStatus]
