"""The adapter and the agent loop, with a scripted model so nothing is spent."""

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from mcp import Client
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from agent.graph import MAX_STEPS, STEP_LIMIT_REPLY, build_graph
from agent.mcp_tools import to_model_tool


class ScriptedModel:
    """Gives each reply in turn, repeating the last, and records what it was shown."""

    def __init__(self, *replies):
        self.replies = replies
        self.seen = []

    def bind_tools(self, tools):
        self.tools = tools
        return self

    async def ainvoke(self, messages):
        self.seen.append(messages)
        reply = self.replies[min(len(self.seen), len(self.replies)) - 1]
        return AIMessage(reply.content, tool_calls=reply.tool_calls)  # a new message each time


def wants(tool, **arguments):
    return AIMessage("", tool_calls=[{"name": tool, "args": arguments, "id": "call-1"}])


@pytest.fixture
def server():
    mcp = MCPServer("Test")
    mcp.received = []

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
    def find(name: str) -> str:
        """Find someone."""
        if name == "nobody":
            raise ToolError("No match. Try another name.")
        return f"found {name}"

    @mcp.tool()
    def send(text: str, idempotency_key: str = "none", approval_token: str = "none") -> str:
        """Send a message."""
        mcp.received.append((text, idempotency_key, approval_token))
        return "sent"

    return mcp


CONFIG = {"configurable": {"thread_id": "1"}}
START = {"messages": [HumanMessage("hi")], "steps": 0}


async def ask(server, model, *answers):
    """Ask one question, giving each list of answers when the agent pauses for approval."""
    async with Client(server) as client:
        graph = await build_graph(client, model, InMemorySaver(), "user-1")
        state = await graph.ainvoke(START, CONFIG)
        for answer in answers:
            state = await graph.ainvoke(Command(resume=answer), CONFIG)
    return state["messages"]


async def test_model_gets_name_description_and_schema(server):
    model = ScriptedModel(AIMessage("hello"))
    await ask(server, model)
    find = model.tools[0]["function"]
    assert (find["name"], find["description"]) == ("find", "Find someone.")
    assert find["parameters"]["properties"]["name"]["type"] == "string"
    assert find["parameters"]["required"] == ["name"]


async def test_hidden_arguments_are_removed_without_changing_the_original():
    mcp = MCPServer("Test")

    @mcp.tool()
    def write(text: str, idempotency_key: str, approval_token: str) -> str:
        """Write."""

    async with Client(mcp) as client:
        [tool] = (await client.list_tools()).tools
    parameters = to_model_tool(tool)["function"]["parameters"]
    assert set(parameters["properties"]) == {"text"}
    assert parameters["required"] == ["text"]
    assert "approval_token" in tool.input_schema["properties"]


async def test_model_cannot_supply_hidden_arguments(server):
    call = wants("send", text="hi", idempotency_key="fake", approval_token="fake")
    await ask(server, ScriptedModel(call, AIMessage("done")), [True])
    [(text, key, token)] = server.received
    assert text == "hi"
    assert key not in ("fake", "none")
    assert token not in ("fake", "none")


async def test_tool_result_goes_back_to_the_model(server):
    model = ScriptedModel(wants("find", name="Priya"), AIMessage("Here she is"))
    messages = await ask(server, model)
    assert messages[-1].text == "Here she is"
    assert isinstance(model.seen[0][0], SystemMessage)
    result = model.seen[1][-1]
    assert isinstance(result, ToolMessage)
    assert (result.text, result.status) == ("found Priya", "success")


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (wants("find", name="nobody"), "No match. Try another name."),
        (wants("find"), "name"),
        (wants("delete_everything"), "There is no tool named delete_everything."),
    ],
    ids=["tool error", "missing argument", "invented tool"],
)
async def test_model_sees_errors_and_can_recover(server, call, expected):
    model = ScriptedModel(call, AIMessage("sorry"))
    messages = await ask(server, model)
    assert model.seen[1][-1].status == "error"
    assert expected in model.seen[1][-1].text
    assert messages[-1].text == "sorry"


async def test_endless_loop_stops_and_the_conversation_still_works(server):
    model = ScriptedModel(wants("find", name="Priya"))
    async with Client(server) as client:
        graph = await build_graph(client, model, InMemorySaver(), "user-1")
        state = await graph.ainvoke(START, CONFIG)
        assert len(model.seen) == MAX_STEPS
        assert state["messages"][-1].text == STEP_LIMIT_REPLY

        # Every tool call has an answer, or the model would refuse the next question.
        calls = sum(len(getattr(m, "tool_calls", [])) for m in state["messages"])
        assert calls == sum(isinstance(m, ToolMessage) for m in state["messages"])

        model.replies = (AIMessage("fresh start"),)
        state = await graph.ainvoke({"messages": [HumanMessage("again")], "steps": 0}, CONFIG)
    assert state["messages"][-1].text == "fresh start"
