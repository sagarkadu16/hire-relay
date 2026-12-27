"""Saved conversations and the chat page: real database, agent and MCP server, a fake Slack."""

import asyncio
from pathlib import Path

import jwt
import pytest
from langchain_core.messages import AIMessage
from mcp import Client
from mcp.server.auth.middleware.auth_context import auth_context_var
from sqlalchemy import text
from streamlit.testing.v1 import AppTest

from agent import conversations
from agent.conversations import ApprovalOutdated, ConversationBusy
from agent.db import ConversationNotFound, SessionLocal, create_conversation, list_conversations
from mcp_server.server import mcp
from tests.test_agent import ScriptedModel
from tests.test_slack_approval import fake_slack as fake_slack
from tests.test_slack_approval import saved_statuses, signed_in, wants_to_send
from ui import sessions

PAGE = str(Path(__file__).parent.parent / "ui" / "page.py")


def token_for(user):
    return jwt.encode({"sub": user}, "x" * 32, algorithm="HS256")


ALICE, BOB = token_for("user-1"), token_for("user-2")


@pytest.fixture
def app(request, monkeypatch):
    """Everything real except the model, the network to the MCP server, and Slack."""
    slack = request.getfixturevalue("fake_slack")

    async def set_up():
        async with conversations.saved_state() as checkpointer:
            await checkpointer.setup()

    asyncio.run(set_up())
    with SessionLocal.begin() as session:
        session.execute(text("DELETE FROM conversations"))

    def connect(access_token):
        # What the login middleware does over HTTP: tell the server who is calling.
        login = signed_in(user=conversations.user_id_from(access_token))
        login.__enter__()
        return Client(mcp)

    def use_model(*replies):
        model = ScriptedModel(*replies)
        monkeypatch.setattr(conversations, "make_model", lambda: model)
        return model

    monkeypatch.setattr(conversations, "connect", connect)
    slack.use_model = use_model
    yield slack
    auth_context_var.set(None)


def start(app, *replies):
    app.use_model(*replies)
    return create_conversation("user-1", "hi")


async def in_new_task(action):
    """Each step in its own task, so nothing is shared, as after an app restart."""
    return await asyncio.create_task(action)


async def assert_raises(kind, action):
    """The MCP client can wrap an error in groups, so look inside them."""
    with pytest.raises(Exception) as caught:
        await in_new_task(action)
    error = caught.value
    while isinstance(error, ExceptionGroup):
        [error] = error.exceptions
    assert isinstance(error, kind)


async def test_approval_survives_a_restart(app):
    chat = start(app, wants_to_send("hello"), AIMessage("Sent."))
    paused = await in_new_task(conversations.ask(ALICE, chat, "send hello"))
    assert paused.approval_id and app.posts == []

    app.use_model(AIMessage("Sent."))
    reopened = await in_new_task(conversations.load(ALICE, chat))
    assert reopened.approval_id == paused.approval_id
    assert reopened.writes[0]["arguments"] == {"text": "hello"}

    done = await in_new_task(conversations.decide(ALICE, chat, reopened.approval_id, [True]))
    assert done.messages[-1].text == "Sent."
    assert len(app.posts) == 1


async def test_another_user_cannot_reach_the_conversation(app):
    chat = start(app, wants_to_send("hello"), AIMessage("Sent."))
    paused = await in_new_task(conversations.ask(ALICE, chat, "send hello"))
    for action in (
        conversations.load(BOB, chat),
        conversations.ask(BOB, chat, "hi"),
        conversations.decide(BOB, chat, paused.approval_id, [True]),
        conversations.finish(BOB, chat),
        conversations.load(BOB, "no-such-id"),
    ):
        with pytest.raises(ConversationNotFound):
            await in_new_task(action)
    assert app.posts == []
    assert list_conversations("user-2") == []
    assert [c.id for c in list_conversations("user-1")] == [chat]


async def test_crash_after_posting_does_not_post_twice(app, monkeypatch):
    chat = start(app, wants_to_send("hello"), AIMessage("Sent."))
    paused = await in_new_task(conversations.ask(ALICE, chat, "send hello"))

    real_call = Client.call_tool

    async def call_then_crash(self, *args, **kwargs):
        await real_call(self, *args, **kwargs)
        raise ConnectionError("the app stopped here")

    with monkeypatch.context() as patch:
        patch.setattr(Client, "call_tool", call_then_crash)
        await assert_raises(
            ConnectionError, conversations.decide(ALICE, chat, paused.approval_id, [True])
        )
    assert len(app.posts) == 1

    app.use_model(AIMessage("It was already sent."))
    halfway = await in_new_task(conversations.load(ALICE, chat))
    assert halfway.unfinished and halfway.approval_id is None
    await assert_raises(ConversationBusy, conversations.ask(ALICE, chat, "another question"))

    done = await in_new_task(conversations.finish(ALICE, chat))
    assert not done.unfinished
    assert "already_sent" in done.messages[-2].text
    assert len(app.posts) == 1
    assert saved_statuses() == ["sent"]


async def test_two_tabs_approving_at_once_post_once(app):
    chat = start(app, wants_to_send("hello"), AIMessage("Sent."))
    paused = await in_new_task(conversations.ask(ALICE, chat, "send hello"))
    app.use_model(AIMessage("Sent."))
    await asyncio.gather(
        *(
            in_new_task(conversations.decide(ALICE, chat, paused.approval_id, [True]))
            for _ in range(2)
        ),
        return_exceptions=True,
    )
    assert len(app.posts) == 1


async def test_an_old_page_cannot_approve_a_newer_message(app):
    chat = start(app, wants_to_send("first"), wants_to_send("second"), AIMessage("Done."))
    first = await in_new_task(conversations.ask(ALICE, chat, "send"))
    second = await in_new_task(conversations.decide(ALICE, chat, first.approval_id, [False]))
    assert second.writes[0]["arguments"] == {"text": "second"}
    await assert_raises(
        ApprovalOutdated, conversations.decide(ALICE, chat, first.approval_id, [True])
    )
    assert app.posts == []


async def test_no_token_is_saved(app):
    chat = start(app, wants_to_send("hello"), AIMessage("Sent."))
    paused = await in_new_task(conversations.ask(ALICE, chat, "send hello"))
    await in_new_task(conversations.decide(ALICE, chat, paused.approval_id, [True]))
    with SessionLocal() as session:
        saved = ""
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes", "conversations"):
            saved += session.scalar(
                text(f"SELECT coalesce(string_agg(t::text, ''), '') FROM {table} t")
            )
            if table in ("checkpoint_blobs", "checkpoint_writes"):
                blobs = session.scalars(text(f"SELECT blob FROM {table} WHERE blob IS NOT NULL"))
                saved += "".join(bytes(blob).decode("latin-1") for blob in blobs)
    assert "hello" in saved  # we are looking in the right place
    assert ALICE not in saved
    assert "approval_token" not in saved
    assert "eyJ" not in saved  # how every JWT starts


# The page


@pytest.fixture
def page(app, monkeypatch):
    monkeypatch.setattr(sessions, "access_token_for", lambda session_id: ALICE)
    return AppTest.from_file(PAGE, default_timeout=20)


def button(page, label):
    return next(b for b in page.button if b.label == label)


def test_page_asks_visitors_to_sign_in():
    page = AppTest.from_file(PAGE, default_timeout=20).run()
    assert not page.exception
    assert not page.chat_input


@pytest.mark.parametrize(("choice", "posts"), [("Approve", 1), ("Decline", 0)])
def test_page_buttons(app, page, choice, posts):
    app.use_model(wants_to_send("hello team"), AIMessage("All done."))
    page.run()
    page.chat_input[0].set_value("send hello").run()
    assert not page.exception
    assert "hello team" in [code.value for code in page.code]
    assert not page.chat_input  # nothing else can be asked while it waits
    assert app.posts == []

    app.use_model(AIMessage("All done."))
    button(page, choice).click().run()
    assert not page.exception
    assert len(app.posts) == posts
    assert "All done." in [m.value for m in page.markdown]
    assert page.chat_input


def test_page_needs_an_answer_for_each_write(app, page):
    app.use_model(wants_to_send("one", "two"), AIMessage("Done."))
    page.run()
    page.chat_input[0].set_value("send both").run()
    app.use_model(AIMessage("Done."))
    button(page, "Decline").click().run()
    assert app.posts == []
    button(page, "Approve").click().run()
    [post] = app.posts
    assert b"two" in post.content


def test_page_reopens_a_waiting_approval(app, page):
    app.use_model(wants_to_send("hello team"), AIMessage("Done."))
    page.run()
    page.chat_input[0].set_value("send hello").run()

    fresh = AppTest.from_file(PAGE, default_timeout=20).run()
    button(fresh, "send hello").click().run()
    assert not fresh.exception
    assert button(fresh, "Approve")


def test_page_never_loads_images_from_text(app, page):
    app.use_model(AIMessage("![x](https://evil.example.com/?data=Priya)"))
    page.run()
    page.chat_input[0].set_value("hi").run()
    assert not [m.value for m in page.markdown if "![" in m.value]


def test_page_explains_a_failure_and_offers_to_continue(app, page, monkeypatch):
    import httpx2

    class Broken(ScriptedModel):
        async def ainvoke(self, messages):
            raise httpx2.ConnectError("secret-host")

    monkeypatch.setattr(conversations, "make_model", lambda: Broken())
    page.run()
    page.chat_input[0].set_value("hi").run()
    assert not page.exception
    assert "Lost the connection" in page.error[0].value
    app.use_model(AIMessage("Hello!"))
    button(page, "Continue").click().run()
    assert "Hello!" in [m.value for m in page.markdown]
