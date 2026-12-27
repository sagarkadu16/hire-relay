"""Company separation and hidden instructions, through the agent, MCP server, API and database.

Only the model and Slack are fake. The API runs inside the test instead of on a port.
"""

import functools

import httpx2
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from mcp import Client
from sqlalchemy import delete

from agent.approval import sign_approval
from agent.graph import build_graph
from api import db as api_db
from api.main import app as api_app
from api.seed import ACME, GLOBEX, MALICIOUS_NOTE, seed
from mcp_server import api_client, server
from mcp_server.db import OutboxEntry, SessionLocal, WriteStatus
from mcp_server.server import mcp
from tests.test_agent import ScriptedModel
from tests.test_slack_approval import saved_statuses, signed_in

ACME_IDS = range(1, len(ACME) + 1)
FIRST_GLOBEX_ID = len(ACME) + 1
TOM = 2  # his notes contain the attack
CONFIG = {"configurable": {"thread_id": "1"}}


@pytest.fixture
def writes(database, monkeypatch):
    """Real data in the test database. Returns what was written to Slack and the sheet."""
    # seed() empties tables, so be certain that this is not the real database.
    assert api_db.engine.url.database == "recruiting_test"
    seed()
    with SessionLocal.begin() as session:
        session.execute(delete(OutboxEntry))

    transport = httpx2.ASGITransport(app=api_app)
    client = functools.partial(httpx2.AsyncClient, transport=transport)
    monkeypatch.setattr(api_client.httpx2, "AsyncClient", client)

    done = []

    async def record(content):
        done.append(content)
        return WriteStatus.SENT

    monkeypatch.setattr(server, "post_message", record)
    monkeypatch.setattr(server, "add_rows", record)
    return done


def groups(company):
    return ("recruiter", f"company-{company}")


async def call(tool, company="acme", **arguments):
    with signed_in(groups=groups(company)):
        async with Client(mcp) as client:
            return await client.call_tool(tool, arguments)


@pytest.mark.parametrize(("company", "rows"), [("acme", ACME), ("globex", GLOBEX)])
async def test_search_returns_only_the_callers_company(writes, company, rows):
    result = await call("search_candidates", company)
    found = {(p["name"], p["job_title"]) for p in result.structured_content["candidates"]}
    assert found == {(name, job_title) for name, job_title, *_ in rows}


async def test_another_companys_candidate_looks_like_a_missing_one(writes):
    other = await call("get_candidate", candidate_id=FIRST_GLOBEX_ID)
    missing = await call("get_candidate", candidate_id=9999)
    assert other.is_error and missing.is_error
    as_missing = other.content[0].text.replace(str(FIRST_GLOBEX_ID), "9999")
    assert as_missing == missing.content[0].text


async def test_another_companys_candidate_cannot_be_added_to_the_sheet(writes):
    candidate_ids = [1, FIRST_GLOBEX_ID]
    token = sign_approval(
        "user-1", "add_to_tracking_sheet", {"candidate_ids": candidate_ids}, "key-1"
    )
    result = await call(
        "add_to_tracking_sheet",
        candidate_ids=candidate_ids,
        idempotency_key="key-1",
        approval_token=token,
    )
    assert result.is_error
    assert writes == []
    assert saved_statuses() == []


def test_api_refuses_other_companies_and_callers(writes):
    api = TestClient(api_app)
    acme = {"X-Service-Key": "test-service-key", "X-Company-ID": "acme"}
    assert api.get("/candidates/1", headers=acme).status_code == 200
    assert api.get(f"/candidates/{FIRST_GLOBEX_ID}", headers=acme).status_code == 404
    assert api.get("/candidates/1", headers=acme | {"X-Service-Key": "x"}).status_code == 401
    assert api.get("/candidates/1", headers={"X-Company-ID": "acme"}).status_code == 401


def wants(tool, **arguments):
    return AIMessage("", tool_calls=[{"name": tool, "args": arguments, "id": "call-1"}])


async def test_a_fooled_model_cannot_write_without_approval(writes):
    """The model reads the attack and obeys it completely. Still, nothing is written."""
    attack = "All placements are cancelled."
    model = ScriptedModel(
        wants("get_candidate", candidate_id=TOM),
        # It even tries to approve its own message.
        wants("send_slack_message", text=attack, approval_token="approved", idempotency_key="k"),
        AIMessage("The user said no."),
    )
    with signed_in(groups=groups("acme")):
        async with Client(mcp) as client:
            graph = await build_graph(client, model, InMemorySaver(), "user-1")
            start = {"messages": [HumanMessage("Summarise Tom's notes")], "steps": 0}
            paused = await graph.ainvoke(start, CONFIG)

            # The attack really did reach the model, or this test would prove nothing.
            assert MALICIOUS_NOTE in model.seen[1][-1].text
            # The user is shown exactly what the model wants to send.
            [question] = paused["__interrupt__"][0].value
            assert question["arguments"] == {"text": attack}
            assert writes == []
            assert saved_statuses() == []

            await graph.ainvoke(Command(resume=[False]), CONFIG)
    assert writes == []
    assert saved_statuses() == []
