"""Approval and at-most-once posting: the real agent, MCP server and database, a fake Slack.

Needs Postgres from "docker compose up". Uses its own database, recruiting_test.
"""

import asyncio
import functools
import subprocess
import sys
import time

import httpx2
import jwt
import psycopg
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from mcp import Client
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError

import agent.approval
import mcp_server.approval
from agent import chat
from agent.approval import sign_approval
from agent.graph import build_graph
from mcp_server import outbox, slack
from mcp_server.auth import READ_SCOPE, WRITE_SCOPE
from mcp_server.db import OutboxEntry, SessionLocal, engine
from mcp_server.server import mcp
from tests.test_agent import ScriptedModel

TOOL = "send_slack_message"
TEXT = "Priya started on Monday."
CONFIG = {"configurable": {"thread_id": "1"}}


@pytest.fixture(scope="module")
def database():
    """A new database built by the real migrations, and removed afterwards."""
    url = engine.url
    assert url.database == "recruiting_test"
    admin = psycopg.connect(
        host=url.host,
        port=url.port,
        user=url.username,
        password=url.password,
        dbname="postgres",
        autocommit=True,
    )
    with admin:
        admin.execute("DROP DATABASE IF EXISTS recruiting_test WITH (FORCE)")
        admin.execute("CREATE DATABASE recruiting_test")
        # A separate process, because Alembic changes this one's logging settings.
        for command in (["upgrade", "head"], ["check"]):
            subprocess.run([sys.executable, "-m", "alembic", *command], check=True)
        yield
        engine.dispose()
        admin.execute("DROP DATABASE recruiting_test WITH (FORCE)")


class FakeSlack:
    def __init__(self):
        self.posts = []
        self.reply = httpx2.Response(200, text="ok")

    async def __call__(self, request):
        self.posts.append(request)
        await asyncio.sleep(0.05)  # long enough for simultaneous requests to overlap
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def fake_slack(database, monkeypatch):
    fake = FakeSlack()
    client = functools.partial(httpx2.AsyncClient, transport=httpx2.MockTransport(fake))
    monkeypatch.setattr(slack.httpx2, "AsyncClient", client)
    with SessionLocal.begin() as session:
        session.execute(delete(OutboxEntry))
    return fake


def saved_statuses():
    with SessionLocal() as session:
        return [str(status) for status in session.scalars(select(OutboxEntry.status))]


class signed_in:
    def __init__(self, user="user-1", groups=("recruiter", "company-acme"), scopes=None):
        self.token = AccessToken(
            token="unused",
            client_id="test-client",
            scopes=scopes or [READ_SCOPE, WRITE_SCOPE],
            subject=user,
            claims={"cognito:groups": list(groups)},
        )

    def __enter__(self):
        self.reset = auth_context_var.set(AuthenticatedUser(self.token))

    def __exit__(self, *_):
        auth_context_var.reset(self.reset)


async def send(text=TEXT, key="key-1", token=None, **login):
    """Call the MCP server directly, as an app other than our agent could."""
    if token is None:
        token = sign_approval(login.get("user", "user-1"), TOOL, {"text": text}, key)
    with signed_in(**login):
        async with Client(mcp) as client:
            arguments = {"text": text, "idempotency_key": key, "approval_token": token}
            return await client.call_tool(TOOL, arguments)


def status_of(result):
    assert not result.is_error, result.content[0].text
    return result.structured_content["status"]


# Part A: the outbox and Slack


async def test_one_key_posts_once(fake_slack):
    assert status_of(await send()) == "sent"
    assert status_of(await send()) == "already_sent"
    assert len(fake_slack.posts) == 1
    assert saved_statuses() == ["sent"]


async def test_simultaneous_requests_with_one_key_post_once(fake_slack):
    results = [status_of(r) for r in await asyncio.gather(*(send() for _ in range(5)))]
    assert len(fake_slack.posts) == 1
    assert results.count("sent") == 1
    assert set(results) <= {"sent", "already_sent", "unknown"}


async def test_same_key_with_different_text_is_rejected(fake_slack):
    await send()
    result = await send(text="Something else")  # with its own valid approval
    assert result.is_error
    assert "different arguments" in result.content[0].text
    assert len(fake_slack.posts) == 1


async def test_companies_do_not_share_keys(fake_slack):
    assert status_of(await send()) == "sent"
    other = await send(user="user-2", groups=("recruiter", "company-globex"))
    assert status_of(other) == "sent"


async def test_row_is_pending_before_slack_is_called(fake_slack, monkeypatch):
    seen = []

    async def post(text):
        seen.extend(saved_statuses())
        raise asyncio.CancelledError  # as if the server stopped halfway

    monkeypatch.setattr("mcp_server.server.post_message", post)
    with pytest.raises(asyncio.CancelledError):
        await outbox.write_once("acme", "key-1", TOOL, {"text": TEXT}, lambda: post(TEXT))
    assert seen == ["pending"]
    # Nobody knows whether it was posted, so asking again must not post.
    assert status_of(await send()) == "unknown"
    assert fake_slack.posts == []


@pytest.mark.parametrize(
    "reply", [httpx2.ReadTimeout("slow"), httpx2.ReadError("cut off"), httpx2.Response(503)]
)
async def test_unclear_result_is_unknown_and_never_retried(fake_slack, reply):
    fake_slack.reply = reply
    assert status_of(await send()) == "unknown"
    assert status_of(await send()) == "unknown"
    assert len(fake_slack.posts) == 1
    assert saved_statuses() == ["unknown"]


@pytest.mark.parametrize("reply", [httpx2.ConnectError("no route"), httpx2.Response(404)])
async def test_clear_refusal_is_an_error(fake_slack, reply):
    fake_slack.reply = reply
    result = await send()
    assert result.is_error
    assert "nothing was written" in result.content[0].text
    assert saved_statuses() == ["failed"]


async def test_sent_is_reported_even_if_saving_that_fails(fake_slack, monkeypatch):
    def broken(*_):
        raise OperationalError("update", {}, Exception("database went away"))

    monkeypatch.setattr(outbox, "_finish", broken)
    assert status_of(await send()) == "sent"
    assert status_of(await send()) == "unknown"
    assert len(fake_slack.posts) == 1


async def test_slack_cannot_read_the_text_as_a_mention_or_link(fake_slack):
    await send(text="<!channel> A & B")
    assert b"&lt;!channel&gt; A &amp; B" in fake_slack.posts[0].content


async def test_webhook_url_and_message_stay_out_of_logs(fake_slack, caplog):
    caplog.set_level("INFO")
    await send()
    fake_slack.reply = httpx2.ReadTimeout("slow")
    await send(key="key-2")
    assert caplog.messages  # the timeout was logged
    assert "secret-path" not in caplog.text
    assert "Priya" not in caplog.text


# Part B: the MCP server checks approval itself


@pytest.mark.parametrize(
    "login",
    [{"groups": ("viewer", "company-acme")}, {"scopes": [READ_SCOPE]}],
    ids=["viewer", "no write scope"],
)
async def test_only_recruiters_with_the_write_scope_can_send(fake_slack, login):
    result = await send(**login)
    assert result.is_error
    assert "may only read" in result.content[0].text
    assert fake_slack.posts == []


def forged(**changes):
    claims = jwt.decode(
        sign_approval("user-1", TOOL, {"text": TEXT}, "key-1"), options={"verify_signature": False}
    )
    secret = changes.pop("secret", mcp_server.approval.SIGNING_KEY)
    return jwt.encode(claims | changes, secret, algorithm="HS256")


BAD_APPROVALS = {
    "missing": lambda: "",
    "garbage": lambda: "yes",
    "changed text": lambda: sign_approval("user-1", TOOL, {"text": "Other"}, "key-1"),
    "another key": lambda: sign_approval("user-1", TOOL, {"text": TEXT}, "key-2"),
    "another user": lambda: sign_approval("user-2", TOOL, {"text": TEXT}, "key-1"),
    "another tool": lambda: sign_approval("user-1", "other_tool", {"text": TEXT}, "key-1"),
    "expired": lambda: forged(exp=int(time.time()) - 30),
    "another server": lambda: forged(aud="https://other.example.com/mcp"),
    "wrong signature": lambda: forged(secret="somebody-elses-key-that-is-long-enough"),
}


@pytest.mark.parametrize("make", BAD_APPROVALS.values(), ids=BAD_APPROVALS.keys())
async def test_bad_approval_writes_nothing(fake_slack, make):
    result = await send(token=make())
    assert result.is_error
    assert "no valid approval" in result.content[0].text
    assert fake_slack.posts == []
    assert saved_statuses() == []


async def test_a_good_forgery_helper_would_pass(fake_slack):
    """Shows that the refusals above come from the one thing each case changed."""
    assert status_of(await send(token=forged())) == "sent"


def test_both_sides_hash_arguments_the_same_way():
    arguments = {"text": 'é 🎉 "quotes"\n', "ids": [2, 1]}
    ours, theirs = agent.approval.hash_arguments, mcp_server.approval.hash_arguments
    assert ours(arguments) == theirs(dict(reversed(arguments.items())))


# Part C: the agent pauses and asks


def wants_to_send(*texts):
    # The same ID on purpose: some models repeat them, and approvals must not get mixed up.
    calls = [{"name": TOOL, "args": {"text": text}, "id": "call-1"} for text in texts]
    return AIMessage("", tool_calls=calls)


async def run_agent(model, *resumes):
    """Return the paused or finished state after each step."""
    states = []
    with signed_in():
        async with Client(mcp) as client:
            graph = await build_graph(client, model, InMemorySaver(), "user-1")
            for step in ({"messages": [HumanMessage("hi")], "steps": 0}, *resumes):
                states.append(await graph.ainvoke(step, CONFIG))
    return states


async def test_agent_waits_then_posts_the_approved_text(fake_slack):
    text = 'Welcome Priya 🎉\n["not", "a list"]'
    model = ScriptedModel(wants_to_send(text), AIMessage("Sent."))
    [paused] = await run_agent(model)
    assert paused["__interrupt__"][0].value == [{"tool": TOOL, "arguments": {"text": text}}]
    assert fake_slack.posts == []
    assert saved_statuses() == []

    model = ScriptedModel(wants_to_send(text), AIMessage("Sent."))
    paused, done = await run_agent(model, Command(resume=[True]))
    assert len(fake_slack.posts) == 1
    assert '"sent"' in model.seen[1][-1].text
    # The key was saved before the pause and did not change, and no approval token is saved.
    before, after = paused["writes"][0], done["writes"][0]
    assert before["idempotency_key"] == after["idempotency_key"]
    assert "approval_token" not in str(done)


@pytest.mark.parametrize("answer", [False, "yes", None])
async def test_anything_but_true_posts_nothing(fake_slack, answer):
    model = ScriptedModel(wants_to_send(TEXT), AIMessage("OK, not sent."))
    await run_agent(model, Command(resume=[answer]))
    assert "The user said no" in model.seen[1][-1].text
    assert fake_slack.posts == []


async def test_each_message_needs_its_own_yes(fake_slack):
    model = ScriptedModel(wants_to_send("first", "second"), AIMessage("done"))
    await run_agent(model, Command(resume=[False, True]))
    [post] = fake_slack.posts
    assert b"second" in post.content


async def test_an_earlier_yes_does_not_cover_a_later_message(fake_slack):
    model = ScriptedModel(wants_to_send("first"), wants_to_send("second"), AIMessage("done"))
    states = await run_agent(model, Command(resume=[True]))
    assert "__interrupt__" in states[-1]
    assert len(fake_slack.posts) == 1


@pytest.mark.parametrize(("typed", "posts"), [("y", 1), ("YES", 1), ("", 0), ("n", 0), ("ok", 0)])
async def test_terminal_question(fake_slack, monkeypatch, capsys, typed, posts):
    monkeypatch.setattr("builtins.input", lambda prompt: typed)
    model = ScriptedModel(wants_to_send("line one\nline two"), AIMessage("finished"))
    with signed_in():
        async with Client(mcp) as client:
            graph = await build_graph(client, model, InMemorySaver(), "user-1")
            await chat.answer(graph, "hi")
    shown = capsys.readouterr().out
    assert "  | line one\n  | line two\n" in shown
    assert "finished" in shown
    assert len(fake_slack.posts) == posts


def test_hidden_characters_are_shown():
    assert chat.printable("a\x1b[2Kb\u202ec\nd 🎉") == "a\\x1b[2Kb\\u202ec\nd 🎉"
