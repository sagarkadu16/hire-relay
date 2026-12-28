"""Prepares a model call's words for a trace, with candidates' names and notes masked.

Used only when TRACE_CONTENT is on. Emails, phone numbers and tokens are masked later, in
shared.tracing, just before a trace leaves. Names are masked here, because only the
conversation's tool results say which words are names.
"""

import json
import re
from collections.abc import Iterator, Sequence
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, ToolMessage

from agent.mcp_tools import visible_arguments
from shared.tracing import change_text


def _content(message: AnyMessage) -> Any:
    """The words, or the record itself if a tool returned one."""
    text = str(message.text)
    if isinstance(message, ToolMessage):
        try:
            return json.loads(text)
        except ValueError:
            pass  # an error message, which is ordinary text
    return text


def _describe(message: AnyMessage) -> dict[str, Any]:
    described = {"role": message.type, "content": _content(message)}
    if isinstance(message, AIMessage) and message.tool_calls:
        described["tool_calls"] = [
            {"tool": call["name"], "arguments": visible_arguments(call)}
            for call in message.tool_calls
        ]
    return described


def _candidates(value: Any) -> Iterator[dict[str, Any]]:
    """Every candidate record inside a tool result. Templates have a name but no job title."""
    if isinstance(value, dict):
        if isinstance(value.get("name"), str) and "job_title" in value:
            yield value
        for item in value.values():
            yield from _candidates(item)
    elif isinstance(value, list):
        for item in value:
            yield from _candidates(item)


def _hide_notes(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "[notes]" if key == "notes" and item else _hide_notes(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_hide_notes(item) for item in value]
    return value


def _hide_names(value: Any, candidates: list[dict[str, Any]]) -> Any:
    """Replace full names in any case, and single parts such as a first name as written."""
    labels: dict[str, str] = {}
    patterns = set()
    for person in candidates:
        label = f"[candidate {person.get('id')}]"
        full = person["name"].strip()
        parts = [part for part in full.split() if len(part) > 1]
        for name in filter(None, [full, *parts]):
            # Two people can share a name, and then an ID would be a guess.
            if labels.setdefault(name.lower(), label) != label:
                labels[name.lower()] = "[name]"
        if full:
            patterns.add((full, f"(?i:{re.escape(full)})"))
        patterns.update((part, re.escape(part)) for part in parts)
    if not patterns:
        return value
    # Longest first, so a full name is replaced once and not part by part.
    ordered = sorted(patterns, key=lambda item: len(item[0]), reverse=True)
    names = re.compile(rf"(?<!\w)(?:{'|'.join(pattern for _, pattern in ordered)})(?!\w)")
    return change_text(
        value, lambda text: names.sub(lambda m: labels.get(m[0].lower(), "[name]"), text)
    )


def masked_messages(messages: Sequence[AnyMessage], known: Sequence[AnyMessage] = ()) -> str:
    """The messages as JSON. Names are also taken from known, the rest of the conversation."""
    results = [_content(m) for m in [*known, *messages] if isinstance(m, ToolMessage)]
    described = _hide_notes([_describe(message) for message in messages])
    return json.dumps(_hide_names(described, list(_candidates(results))), ensure_ascii=False)
