"""The adapter between MCP tools and the model. It translates both ways and hides arguments."""

import copy
from typing import Any

from langchain_core.messages import ToolCall, ToolMessage
from mcp import Client
from mcp.types import Tool

# Write tools need these. The agent fills them in, and the model must never see or choose them.
HIDDEN_ARGUMENTS = {"idempotency_key", "approval_token"}


def to_model_tool(tool: Tool) -> dict[str, Any]:
    """Describe an MCP tool in the format that bind_tools accepts, without hidden arguments."""
    schema = copy.deepcopy(tool.input_schema)
    for name in HIDDEN_ARGUMENTS:
        schema.get("properties", {}).pop(name, None)
    if "required" in schema:
        schema["required"] = [name for name in schema["required"] if name not in HIDDEN_ARGUMENTS]
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": schema,
        },
    }


def is_write(tool: Tool) -> bool:
    """Anything not clearly marked read-only needs approval, so a missing label is safe."""
    return tool.annotations is None or tool.annotations.read_only_hint is not True


def visible_arguments(call: ToolCall) -> dict[str, Any]:
    """What the model asked for. If it invents a hidden argument, drop it."""
    return {name: v for name, v in call["args"].items() if name not in HIDDEN_ARGUMENTS}


async def describe_candidates(client: Client, arguments: dict[str, Any]) -> list[str]:
    """Names for any candidate IDs in a write, because a person cannot judge bare numbers.

    They come from the server and not from the model, which could give a wrong name.
    """
    ids = arguments.get("candidate_ids")
    lines = []
    for candidate_id in ids if isinstance(ids, list) else []:
        result = await client.call_tool("get_candidate", {"candidate_id": candidate_id})
        if result.is_error:
            lines.append(f"{candidate_id}: could not be looked up")
        else:
            person = result.structured_content
            placed = person["placed_date"] or "not placed"
            lines.append(f"{candidate_id}: {person['name']}, {person['job_title']}, {placed}")
    return lines


async def run_tool_call(
    client: Client, call: ToolCall, hidden: dict[str, str] | None = None
) -> ToolMessage:
    """Run the tool the model asked for, and return the result or the error as a message.

    hidden holds the arguments that our own code adds to an approved write.

    A tool's own errors go back to the model so it can correct itself. A lost connection or an
    expired login raises instead, because the model cannot fix those.
    """
    arguments = visible_arguments(call) | (hidden or {})
    result = await client.call_tool(call["name"], arguments)
    return ToolMessage(
        content="\n".join(block.text for block in result.content if block.type == "text"),
        tool_call_id=call["id"],
        name=call["name"],
        status="error" if result.is_error else "success",
    )
