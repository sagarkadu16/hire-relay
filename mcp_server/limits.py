"""Stops one user, or a model stuck in a loop, from calling tools too often.

Counts are kept in memory, so each copy of this server counts separately.
"""

import time
from collections import defaultdict, deque

from mcp.server.mcpserver.exceptions import ToolError

# Generous for a person: approving 20 candidates looks up 20 names at once.
CALLS_PER_MINUTE = 120

_calls: defaultdict[str, deque[float]] = defaultdict(deque)


def check_rate(user_id: str) -> None:
    """Count one tool call. Raise ToolError if there were too many in the last 60 seconds."""
    now = time.monotonic()
    calls = _calls[user_id]
    while calls and now - calls[0] >= 60:
        calls.popleft()
    if len(calls) >= CALLS_PER_MINUTE:
        raise ToolError(
            "Too many requests. Stop calling tools, and tell the user to try again in a minute."
        )
    calls.append(now)
