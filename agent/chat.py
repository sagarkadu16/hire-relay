"""Chat with the agent in the terminal. Start the API and the MCP server first.

uv run python -m agent.chat                              have a conversation
uv run python -m agent.chat "Who was placed this week?"  ask one question
"""

import asyncio
import os
import sys
from typing import Any

import httpx2
import jwt
from dotenv import load_dotenv
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_openrouter import ChatOpenRouter
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from mcp import Client
from mcp.client.oauth import AuthorizationRequiredError, BearerAuth
from openrouter.errors import OpenRouterError

from agent.graph import build_graph
from agent.login import login

DEFAULT_MODEL = "anthropic/claude-sonnet-5.6"
MODEL_TIMEOUT_MS = 60_000  # this package counts in milliseconds


def make_model() -> ChatOpenRouter:
    return ChatOpenRouter(
        model=os.environ.get("OPENROUTER_MODEL") or DEFAULT_MODEL,
        api_key=os.environ["OPENROUTER_API_KEY"],
        timeout=MODEL_TIMEOUT_MS,
        max_retries=2,
        max_tokens=4096,
    )


def printable(text: str) -> str:
    """Show hidden characters as codes, so text cannot erase or disguise what is on screen."""
    return "".join(
        c if c.isprintable() or c == "\n" else c.encode("unicode_escape").decode() for c in text
    )


def ask_yes_or_no(write: dict[str, Any]) -> bool:
    """Show one write exactly as it will be sent. Anything except y or yes means no."""
    print(f"\nApproval needed: {write['tool']}")
    shown = write["arguments"] | ({"candidates": "\n".join(d)} if (d := write["details"]) else {})
    for name, value in shown.items():
        print(f"  {name}:")
        # The bar marks every line of the content, so it cannot pretend to be our own question.
        for line in printable(str(value)).split("\n"):
            print(f"  | {line}")
    return input("Do this? [y/N] ").strip().lower() in ("y", "yes")


async def answer(graph: CompiledStateGraph, question: str) -> None:
    """Send one question, and pause for the user's yes or no whenever the agent wants to write."""
    # Steps restart at 0 for each question. Earlier messages stay, so follow-ups work.
    start = {"messages": [HumanMessage(question)], "steps": 0}
    writes = await run_until_pause(graph, start)
    while writes:
        answers = [await asyncio.to_thread(ask_yes_or_no, write) for write in writes]
        writes = await run_until_pause(graph, Command(resume=answers))


async def run_until_pause(
    graph: CompiledStateGraph, graph_input: dict | Command
) -> list[dict[str, Any]] | None:
    """Print each step. Return the writes that need approval, or None when finished."""
    config = {"configurable": {"thread_id": "terminal"}}
    writes = None
    async for update in graph.astream(graph_input, config, stream_mode="updates"):
        for node, change in update.items():
            if node == "__interrupt__":
                writes = change[0].value
                continue
            for message in change.get("messages", []):
                if isinstance(message, AIMessage):
                    for call in message.tool_calls:
                        print(f"  [tool] {call['name']} {call['args']}")
                    if message.text:
                        print(f"\n{message.text}\n")
                elif isinstance(message, ToolMessage) and message.status == "error":
                    print(f"  [tool error] {message.text}")
    return writes


async def chat(access_token: str, question: str | None) -> None:
    # Not verified here, because it came straight from Cognito. The MCP server does verify it,
    # and refuses an approval signed for anyone else.
    user_id = jwt.decode(access_token, options={"verify_signature": False})["sub"]
    async with Client(os.environ["MCP_SERVER_URL"], auth=BearerAuth(access_token)) as client:
        graph = await build_graph(client, make_model(), InMemorySaver(), user_id)
        if question:
            await answer(graph, question)
            return
        print("Ask a question, or press Enter on an empty line to leave.")
        while question := (await asyncio.to_thread(input, "> ")).strip():
            await answer(graph, question)


def first_error(error: BaseException) -> BaseException:
    """Groups can hold other groups, so keep opening them until a real error appears."""
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return error


def main() -> None:
    load_dotenv()
    for name in ("OPENROUTER_API_KEY", "APPROVAL_SIGNING_KEY"):
        if not os.environ.get(name):
            sys.exit(f"Add {name} to .env first.")
    question = " ".join(sys.argv[1:]) or None
    problem = None
    # "except*" also finds errors that the MCP client has wrapped in a group.
    try:
        asyncio.run(chat(login()["access_token"], question))
    except* AuthorizationRequiredError:
        problem = "Your sign-in was refused or has expired. Run this again to sign in."
    except* OpenRouterError as errors:
        problem = f"The model request failed: {first_error(errors)}"
    except* httpx2.TransportError:
        problem = (
            "Lost the connection to the MCP server. Is it running? "
            "If you had just approved something, check whether it was done before trying again."
        )
    if problem:
        sys.exit(problem)


if __name__ == "__main__":
    main()
