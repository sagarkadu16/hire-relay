"""Chat with the agent in the terminal. Start the API and the MCP server first.

uv run python -m agent.chat                              have a conversation
uv run python -m agent.chat "Who was placed this week?"  ask one question
"""

import asyncio
import os
import sys

import httpx2
from dotenv import load_dotenv
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_openrouter import ChatOpenRouter
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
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


async def answer(graph: CompiledStateGraph, question: str) -> None:
    """Send one question, printing each tool call and then the answer."""
    config = {"configurable": {"thread_id": "terminal"}}
    # Steps restart at 0 for each question. Earlier messages stay, so follow-ups work.
    start = {"messages": [HumanMessage(question)], "steps": 0}
    async for update in graph.astream(start, config, stream_mode="updates"):
        for change in update.values():
            for message in change["messages"]:
                if isinstance(message, AIMessage):
                    for call in message.tool_calls:
                        print(f"  [tool] {call['name']} {call['args']}")
                    if message.text:
                        print(f"\n{message.text}\n")
                elif isinstance(message, ToolMessage) and message.status == "error":
                    print(f"  [tool error] {message.text}")


async def chat(access_token: str, question: str | None) -> None:
    async with Client(os.environ["MCP_SERVER_URL"], auth=BearerAuth(access_token)) as client:
        graph = await build_graph(client, make_model(), InMemorySaver())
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
    if not os.environ.get("OPENROUTER_API_KEY"):
        sys.exit("Add OPENROUTER_API_KEY to .env first.")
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
        problem = "Lost the connection to the MCP server. Is it running?"
    if problem:
        sys.exit(problem)


if __name__ == "__main__":
    main()
