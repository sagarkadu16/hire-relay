"""Makes each approved write happen at most once.

A row is saved before calling the other service. If anything goes wrong later, the row still
shows that we tried, so the same request is never sent twice.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from mcp_server.approval import hash_arguments
from mcp_server.db import OutboxEntry, SessionLocal, WriteStatus
from mcp_server.models import WriteOutcome
from shared.tracing import tracer

logger = logging.getLogger(__name__)

NOT_DONE = (
    "The other service refused this, so nothing was written. Do not call the tool again now. "
    "Tell the user it failed."
)
KEY_REUSED = "This request was already used with different arguments. Nothing was written."


def _reserve(company_id: str, key: str, tool: str, arguments_hash: str) -> WriteStatus | None:
    """Save a pending row and return None, or return the status of the row already there."""
    with SessionLocal.begin() as session:
        new_id = session.scalar(
            insert(OutboxEntry)
            .values(
                company_id=company_id,
                idempotency_key=key,
                tool=tool,
                arguments_hash=arguments_hash,
                status=WriteStatus.PENDING,
            )
            .on_conflict_do_nothing(index_elements=["company_id", "idempotency_key"])
            .returning(OutboxEntry.id)
        )
        if new_id is not None:
            return None
        saved = session.scalars(
            select(OutboxEntry).where(
                OutboxEntry.company_id == company_id, OutboxEntry.idempotency_key == key
            )
        ).one()
        if (saved.tool, saved.arguments_hash) != (tool, arguments_hash):
            raise ToolError(KEY_REUSED)
        return saved.status


def _finish(company_id: str, key: str, status: WriteStatus) -> None:
    with SessionLocal.begin() as session:
        session.execute(
            update(OutboxEntry)
            .where(OutboxEntry.company_id == company_id, OutboxEntry.idempotency_key == key)
            .values(status=status)
        )


async def write_once(
    company_id: str,
    key: str,
    tool: str,
    arguments: dict[str, Any],
    send: Callable[[], Awaitable[WriteStatus]],
    was_written: Callable[[], Awaitable[bool]] | None = None,
) -> WriteOutcome:
    """Call send() unless this key was used before. send() must never retry.

    was_written() looks in the other service for this key, to settle an unclear result. Leave it
    out if the service cannot be searched, as with a Slack webhook.

    Check the caller and the approval before calling this.
    """
    # Database calls block, so keep them off the event loop.
    saved = await asyncio.to_thread(_reserve, company_id, key, tool, hash_arguments(arguments))
    if saved is None:
        with tracer.start_as_current_span("external write") as span:
            span.set_attribute("gen_ai.tool.name", tool)
            status = await send()
            span.set_attribute("recruiting.result", status)
    else:
        status = saved

    # Pending means another call is still running, or we crashed halfway. Either way, unclear.
    unclear = status in (WriteStatus.PENDING, WriteStatus.UNKNOWN)
    if unclear and was_written is not None and await was_written():
        status = WriteStatus.SENT

    if status is not saved:
        try:
            await asyncio.to_thread(_finish, company_id, key, status)
        except SQLAlchemyError:
            # The write already happened, so report it. An error here could cause a second one.
            logger.exception("Could not save that the result of %s was %s", tool, status)

    if status is WriteStatus.FAILED:
        raise ToolError(NOT_DONE)
    if status is WriteStatus.SENT:
        return "sent" if saved is None else "already_sent"
    return "unknown"
