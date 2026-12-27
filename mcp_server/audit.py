"""A permanent record of every write: who, what, when, who approved it, and the result.

Our code only ever adds rows. An approved write gets two: "approved" before it starts, and then
its result. If the second is missing, the server stopped halfway.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import anyio
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy.exc import SQLAlchemyError

from mcp_server.auth import Caller
from mcp_server.db import AuditEntry, SessionLocal
from shared.tracing import current_trace_id

logger = logging.getLogger(__name__)


def _save(entry: AuditEntry) -> None:
    with SessionLocal.begin() as session:
        session.add(entry)


@dataclass
class Audit:
    caller: Caller
    tool: str
    summary: str
    key: str
    approved_by: str | None = None
    result: str = "error"

    async def approved(self, user_id: str) -> None:
        """Record the approval. If this cannot be saved it raises, so nothing is written."""
        self.approved_by = user_id
        await self.save("approved")

    async def save(self, result: str) -> None:
        entry = AuditEntry(
            company_id=self.caller.company_id,
            user_id=self.caller.user_id,
            tool=self.tool,
            summary=self.summary,
            idempotency_key=self.key,
            approved_by=self.approved_by,
            result=result,
            trace_id=current_trace_id(),
        )
        await asyncio.to_thread(_save, entry)


@asynccontextmanager
async def audited(caller: Caller, tool: str, summary: str, key: str) -> AsyncIterator[Audit]:
    """Record how a write ends, whatever happens inside.

    The summary must not contain candidates' personal details or message text.
    """
    audit = Audit(caller, tool, summary, key)
    try:
        yield audit
    except ToolError:
        audit.result = "failed" if audit.approved_by else "refused"
        raise
    except BaseException:  # also when the request is cancelled
        audit.result = "error"
        raise
    finally:
        with anyio.CancelScope(shield=True):
            try:
                await audit.save(audit.result)
            except SQLAlchemyError:
                # The write is already over. An error now could make someone repeat it.
                logger.exception("Audit row missing: %s ended as %s", tool, audit.result)
