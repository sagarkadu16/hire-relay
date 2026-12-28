"""Tracing, the audit log, the rate limit and the cost cap."""

import json

import httpx2
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from mcp import Client
from mcp.client.oauth import BearerAuth
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError

from agent import conversations
from agent.graph import COST_LIMIT_REPLY, MAX_COST, build_graph, new_question
from agent.trace_content import masked_messages
from mcp_server import audit, limits
from mcp_server.db import AuditEntry, SessionLocal
from mcp_server.models import CandidateDetail
from mcp_server.server import mcp
from shared.tracing import ALLOWED, INPUT, OUTPUT, CleanExporter, mask, start_tracing, tracer
from tests.test_agent import ScriptedModel
from tests.test_auth import make_token
from tests.test_auth import url as url
from tests.test_conversations import ALICE, start
from tests.test_conversations import app as app
from tests.test_slack_approval import TEXT, TOOL, saved_statuses, send, signed_in, wants_to_send
from tests.test_slack_approval import fake_slack as fake_slack


@pytest.fixture(scope="module")
def exporter():
    memory = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(CleanExporter(memory)))
    trace.set_tracer_provider(provider)  # OpenTelemetry allows this once per process
    return memory


@pytest.fixture
def spans(exporter):
    exporter.clear()
    return exporter


@pytest.fixture
def audit_rows(request):
    request.getfixturevalue("database")
    with SessionLocal.begin() as session:
        session.execute(delete(AuditEntry))

    def read():
        with SessionLocal() as session:
            return list(session.scalars(select(AuditEntry).order_by(AuditEntry.id)))

    return read


# Tracing


async def test_one_trace_goes_from_the_chat_to_slack(app, spans, audit_rows):
    chat = start(app, wants_to_send("secret words"), AIMessage("Sent."))
    paused = await conversations.ask(ALICE, chat, "a private question")
    spans.clear()
    app.use_model(AIMessage("Sent."))
    await conversations.decide(ALICE, chat, paused.approval_id, [True])

    finished = {span.name: span for span in spans.get_finished_spans()}
    path = ["external write", f"tools/call {TOOL}", "chat"]
    for child, parent in zip(path, path[1:], strict=False):
        assert finished[child].parent.span_id == finished[parent].context.span_id
    assert finished["external write"].attributes["recruiting.result"] == "sent"
    assert finished["chat"].attributes["langfuse.session.id"] == chat

    # The audit row points to the same trace.
    trace_id = format(finished["chat"].context.trace_id, "032x")
    assert audit_rows()[-1].trace_id == trace_id

    everything = " ".join(span.to_json() for span in spans.get_finished_spans())
    for private in ("secret words", "private question", ALICE, "Sent."):
        assert private not in everything


async def test_the_trace_continues_across_http(url, spans):
    """In the app, the agent and the MCP server are separate programs."""
    async with Client(url, auth=BearerAuth(make_token("viewer", "company-acme"))) as client:
        spans.clear()
        with tracer.start_as_current_span("chat"):
            await client.call_tool("search_candidates", {})
    finished = {span.name: span for span in spans.get_finished_spans()}
    server_side = finished["tools/call search_candidates"]
    agent_side = finished["MCP send tools/call search_candidates"]
    assert server_side.parent.span_id == agent_side.context.span_id
    assert agent_side.parent.span_id == finished["chat"].context.span_id


async def test_model_calls_record_size_and_price(spans):
    reply = AIMessage(
        "Hello Priya",
        response_metadata={"model_name": "some-model", "cost": 0.01},
        usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
    )

    class Model(ScriptedModel):
        async def ainvoke(self, messages):
            return reply

    async with Client(mcp) as client:
        graph = await build_graph(client, Model(), InMemorySaver(), "user-1")
        await graph.ainvoke(new_question("hi"), {"configurable": {"thread_id": "1"}})
    [span] = [s for s in spans.get_finished_spans() if s.name == "model call"]
    assert span.attributes["gen_ai.usage.cost"] == 0.01
    assert span.attributes["gen_ai.usage.input_tokens"] == 10
    assert "Priya" not in span.to_json()


def test_only_approved_fields_leave_even_when_something_fails(spans):
    with pytest.raises(ValueError), tracer.start_as_current_span("step") as span:
        span.set_attributes({"error.type": "ValueError", "message": "Priya"})
        raise ValueError("could not save Priya")
    [sent] = spans.get_finished_spans()
    assert set(sent.attributes) <= ALLOWED
    assert sent.status.status_code is StatusCode.ERROR
    assert "Priya" not in sent.to_json()


# Tracing the words, which is off unless TRACE_CONTENT is "true"

PRIYA = {"id": 12, "name": "Priya Shah", "job_title": "Nurse", "notes": "Wants part-time work"}


def tool_result(value):
    return ToolMessage(json.dumps(value), tool_call_id="call-1", name="a_tool")


async def trace_one_question(spans, reply):
    async with Client(mcp) as client:
        graph = await build_graph(client, ScriptedModel(reply), InMemorySaver(), "user-1")
        question = new_question("Tell me about PRIYA SHAH")
        question["messages"].insert(0, tool_result(PRIYA))
        await graph.ainvoke(question, {"configurable": {"thread_id": "1"}})
    [span] = [s for s in spans.get_finished_spans() if s.name == "model call"]
    return span


@pytest.mark.parametrize("setting", ["", "false", "1"])
async def test_words_are_not_traced_by_default(spans, monkeypatch, setting):
    monkeypatch.setenv("TRACE_CONTENT", setting)
    span = await trace_one_question(spans, AIMessage("Priya is a nurse."))
    assert not {INPUT, OUTPUT} & set(span.attributes)


async def test_words_are_traced_and_masked_when_turned_on(spans, monkeypatch):
    monkeypatch.setenv("TRACE_CONTENT", "true")
    reply = AIMessage("Priya is a nurse. Write to priya@example.com or +44 7700 900123.")
    span = await trace_one_question(spans, reply)
    [output] = json.loads(span.attributes[OUTPUT])
    assert output["content"] == "[candidate 12] is a nurse. Write to [email] or [phone]."
    sent = json.loads(span.attributes[INPUT])
    assert sent[-1] == {"role": "human", "content": "Tell me about [candidate 12]"}
    for private in ("priya", "shah", "part-time", "7700"):
        assert private not in span.to_json().lower()


async def test_only_content_fields_are_added_when_turned_on(spans, monkeypatch):
    monkeypatch.setenv("TRACE_CONTENT", "true")
    with tracer.start_as_current_span("step") as span:
        span.set_attributes({"message": "Priya", INPUT: "a@example.com"})
    [sent] = spans.get_finished_spans()
    assert dict(sent.attributes) == {INPUT: "[email]"}


def test_hidden_arguments_are_never_traced():
    arguments = {"text": "Hi", "idempotency_key": "key-1", "approval_token": "secret-1"}
    call = {"name": TOOL, "args": arguments, "id": "call-1"}
    [message] = json.loads(masked_messages([AIMessage("", tool_calls=[call])]))
    assert message["tool_calls"] == [{"tool": TOOL, "arguments": {"text": "Hi"}}]


def test_people_who_share_a_name_are_not_mixed_up():
    people = [PRIYA, PRIYA | {"id": 13, "name": "Priya Rao"}]
    messages = [tool_result({"candidates": people}), HumanMessage("Priya, Priya Shah, Priya Rao")]
    assert json.loads(masked_messages(messages))[1]["content"] == (
        "[name], [candidate 12], [candidate 13]"
    )


def test_template_names_stay_readable():
    template = {"id": 1, "name": "First week check-in", "body": "Hi {names}"}
    [message] = json.loads(masked_messages([tool_result({"templates": [template]})]))
    assert message["content"]["templates"] == [template]


def test_masking_keeps_dates_and_valid_json():
    token = make_token("viewer", "company-acme")
    text = f'Line\nme@example.com "2026-01-31 2026-02-01" {token}\n(020) 7946-0958'
    assert json.loads(mask(json.dumps([text]))) == [
        'Line\n[email] "2026-01-31 2026-02-01" [token]\n[phone]'
    ]


def test_the_app_works_without_langfuse():
    assert start_tracing("test") is False


def test_a_bad_record_is_not_quoted_in_the_error():
    with pytest.raises(ValidationError) as caught:
        CandidateDetail.model_validate({"id": "x", "name": 5, "notes": "Priya's phone number"})
    assert "Priya" not in str(caught.value)


# Audit log


async def test_audit_says_who_approved_what_and_how_it_ended(fake_slack, audit_rows):
    await send()
    approved, done = audit_rows()
    assert (approved.result, done.result) == ("approved", "sent")
    for row in (approved, done):
        assert (row.company_id, row.user_id, row.approved_by) == ("acme", "user-1", "user-1")
        assert (row.tool, row.idempotency_key) == (TOOL, "key-1")
        assert row.summary == f"{len(TEXT)} characters"
        assert row.created_at

    await send()
    assert audit_rows()[-1].result == "already_sent"


async def test_refused_attempts_are_recorded(fake_slack, audit_rows):
    await send(token="invented")
    await send(groups=("viewer", "company-acme"))
    rows = audit_rows()
    assert [row.result for row in rows] == ["refused", "refused"]
    assert [row.approved_by for row in rows] == [None, None]


@pytest.mark.parametrize(
    ("reply", "result"),
    [(httpx2.ReadTimeout("slow"), "unknown"), (httpx2.Response(404), "failed")],
)
async def test_other_endings_are_recorded(fake_slack, audit_rows, reply, result):
    fake_slack.reply = reply
    await send()
    assert audit_rows()[-1].result == result


async def test_nothing_is_written_if_the_approval_cannot_be_recorded(
    fake_slack, audit_rows, monkeypatch
):
    def broken(entry):
        raise OperationalError("insert", {}, Exception("database went away"))

    monkeypatch.setattr(audit, "_save", broken)
    assert (await send()).is_error
    assert fake_slack.posts == []
    assert saved_statuses() == []


async def test_a_finished_write_is_reported_even_if_the_last_row_fails(
    fake_slack, audit_rows, monkeypatch
):
    save = audit._save

    def fails_at_the_end(entry):
        if entry.result != "approved":
            raise OperationalError("insert", {}, Exception("database went away"))
        save(entry)

    monkeypatch.setattr(audit, "_save", fails_at_the_end)
    result = await send()
    assert result.structured_content == {"status": "sent"}
    assert [row.result for row in audit_rows()] == ["approved"]


# Limits


async def test_too_many_calls_are_refused_for_that_user_only(fake_slack, monkeypatch):
    monkeypatch.setattr(limits, "CALLS_PER_MINUTE", 2)
    for key in ("a", "b"):
        assert not (await send(key=key)).is_error
    refused = await send(key="c")
    assert "Too many requests" in refused.content[0].text
    assert not (await send(key="d", user="user-2")).is_error
    assert len(fake_slack.posts) == 3


def test_the_limit_clears_after_a_minute(monkeypatch):
    now = 1000.0
    monkeypatch.setattr(limits.time, "monotonic", lambda: now)
    monkeypatch.setattr(limits, "CALLS_PER_MINUTE", 1)
    limits.check_rate("user-1")
    with pytest.raises(limits.ToolError):
        limits.check_rate("user-1")
    now += 60
    limits.check_rate("user-1")


async def test_an_expensive_question_stops_before_writing(fake_slack):
    class Expensive(ScriptedModel):
        async def ainvoke(self, messages):
            reply = await super().ainvoke(messages)
            reply.response_metadata = {"cost": MAX_COST}
            return reply

    model = Expensive(wants_to_send(TEXT), AIMessage("Hello again."))
    config = {"configurable": {"thread_id": "1"}}
    with signed_in():
        async with Client(mcp) as client:
            graph = await build_graph(client, model, InMemorySaver(), "user-1")
            state = await graph.ainvoke(new_question("send it"), config)
            assert state["messages"][-1].text == COST_LIMIT_REPLY
            assert "__interrupt__" not in state

            # The next question starts from zero, and its history is still valid.
            state = await graph.ainvoke(new_question("hi"), config)
            assert state["messages"][-1].text == "Hello again."
            assert state["cost"] == MAX_COST
    assert fake_slack.posts == []


async def test_cost_adds_up_over_an_approval_pause(fake_slack):
    class Priced(ScriptedModel):
        async def ainvoke(self, messages):
            reply = await super().ainvoke(messages)
            reply.response_metadata = {"cost": 0.01}
            return reply

    config = {"configurable": {"thread_id": "1"}}
    with signed_in():
        async with Client(mcp) as client:
            model = Priced(wants_to_send(TEXT), AIMessage("Sent."))
            graph = await build_graph(client, model, InMemorySaver(), "user-1")
            await graph.ainvoke({"messages": [HumanMessage("send")], "steps": 0}, config)
            state = await graph.ainvoke(Command(resume=[True]), config)
    assert state["cost"] == pytest.approx(0.02)
