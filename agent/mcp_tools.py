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


async def run_tool_call(client: Client, call: ToolCall) -> ToolMessage:
    """Run the tool the model asked for, and return the result or the error as a message.

    A tool's own errors go back to the model so it can correct itself. A lost connection or an
    expired login raises instead, because the model cannot fix those.
    """
    # If the model invents a hidden argument, drop it.
    arguments = {name: v for name, v in call["args"].items() if name not in HIDDEN_ARGUMENTS}
    result = await client.call_tool(call["name"], arguments)
    return ToolMessage(
        content="\n".join(block.text for block in result.content if block.type == "text"),
        tool_call_id=call["id"],
        name=call["name"],
        status="error" if result.is_error else "success",
    )
