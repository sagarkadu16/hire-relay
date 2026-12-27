"""Everything the UI can do with a saved conversation: open, ask, decide and finish.

Each function takes the user's access token and checks who owns the conversation first.
"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import jwt
from langchain_core.messages import AnyMessage
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from mcp import Client
from mcp.client.oauth import BearerAuth

from agent.chat import make_model
from agent.db import check_owner, engine
from agent.graph import build_graph, new_question
from shared.tracing import tracer


class ConversationBusy(Exception):
    """A question cannot be asked while an earlier one is unfinished."""


class ApprovalOutdated(Exception):
    """The user answered a question that is no longer the one being asked."""


@dataclass(frozen=True)
class View:
    """What the UI shows."""

    messages: list[AnyMessage]
    approval_id: str | None  # set when the agent is waiting for a yes or no
    writes: list[dict[str, Any]]  # what it wants to do
    unfinished: bool  # it stopped halfway, for example because the app was restarted


def user_id_from(access_token: str) -> str:
    # Not verified here, because our own login got it straight from Cognito. The MCP server
    # verifies it on every call.
    return jwt.decode(access_token, options={"verify_signature": False})["sub"]


def saved_state() -> Any:
    url = engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    return AsyncPostgresSaver.from_conn_string(url)


def connect(access_token: str) -> Client:
    # Tokens are tied to MCP_SERVER_URL. Inside Docker, the same server has another address.
    url = os.environ.get("MCP_CONNECT_URL") or os.environ["MCP_SERVER_URL"]
    return Client(url, auth=BearerAuth(access_token))


@asynccontextmanager
async def _open(
    access_token: str, conversation_id: str
) -> AsyncIterator[tuple[CompiledStateGraph, dict[str, Any]]]:
    """The only way to reach a saved conversation, so the owner is always checked."""
    user_id = user_id_from(access_token)
    await asyncio.to_thread(check_owner, conversation_id, user_id)
    # A new MCP client each time, so it can never carry another user's token.
    async with saved_state() as checkpointer, connect(access_token) as client:
        graph = await build_graph(client, make_model(), checkpointer, user_id)
        # One trace for everything done here. The conversation ID connects a question's trace to
        # the trace of its approval, which can be much later.
        with tracer.start_as_current_span("chat") as span:
            span.set_attribute("langfuse.session.id", conversation_id)
            span.set_attribute("langfuse.user.id", user_id)
            yield graph, {"configurable": {"thread_id": conversation_id}}


async def _view(graph: CompiledStateGraph, config: dict[str, Any]) -> View:
    state = await graph.aget_state(config)
    waiting = state.interrupts[0] if state.interrupts else None
    return View(
        messages=state.values.get("messages", []),
        approval_id=waiting.id if waiting else None,
        writes=waiting.value if waiting else [],
        unfinished=bool(state.next) and waiting is None,
    )


async def _run(graph: CompiledStateGraph, graph_input: Any, config: dict[str, Any]) -> View:
    # "sync" saves each step before starting the next one, so a crash loses nothing.
    await graph.ainvoke(graph_input, config, durability="sync")
    return await _view(graph, config)


async def load(access_token: str, conversation_id: str) -> View:
    async with _open(access_token, conversation_id) as (graph, config):
        return await _view(graph, config)


async def ask(access_token: str, conversation_id: str, question: str) -> View:
    async with _open(access_token, conversation_id) as (graph, config):
        if (await graph.aget_state(config)).next:
            raise ConversationBusy
        return await _run(graph, new_question(question), config)


async def decide(
    access_token: str, conversation_id: str, approval_id: str, answers: list[bool]
) -> View:
    """Answer one approval question, with one True or False for each write."""
    async with _open(access_token, conversation_id) as (graph, config):
        # The page may be old. A yes must only count for what the user was looking at.
        if (await _view(graph, config)).approval_id != approval_id:
            raise ApprovalOutdated
        return await _run(graph, Command(resume={approval_id: answers}), config)


async def finish(access_token: str, conversation_id: str) -> View:
    """Continue after an interruption. An approved write keeps its key, so it happens once."""
    async with _open(access_token, conversation_id) as (graph, config):
        view = await _view(graph, config)
        return await _run(graph, None, config) if view.unfinished else view
