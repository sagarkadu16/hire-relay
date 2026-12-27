"""Checks that a person approved this exact write.

The agent signs an approval after the user says yes. This server checks it on every write,
because anyone with a valid login can call a tool without going through our agent.
"""

import hashlib
import json
import logging
import os
from typing import Any

import jwt
from dotenv import load_dotenv
from mcp.server.mcpserver.exceptions import ToolError

from mcp_server.auth import SERVER_URL

load_dotenv()

logger = logging.getLogger(__name__)

SIGNING_KEY = os.environ["APPROVAL_SIGNING_KEY"]
if len(SIGNING_KEY) < 32:
    raise RuntimeError("APPROVAL_SIGNING_KEY must have at least 32 characters")

CLOCK_DIFFERENCE_SECONDS = 5
NOT_APPROVED = (
    "Nothing was written, because there is no valid approval for this exact request. "
    "Tell the user it was not approved."
)


def hash_arguments(arguments: dict[str, Any]) -> str:
    """Must match hash_arguments in agent/approval.py, or every approval is refused."""
    text = json.dumps(arguments, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def require_approval(
    approval_token: str, user_id: str, tool: str, arguments: dict[str, Any], key: str
) -> None:
    """Raise ToolError unless the token covers this user, tool, arguments and key."""
    try:
        claims = jwt.decode(
            approval_token,
            SIGNING_KEY,
            algorithms=["HS256"],
            audience=SERVER_URL,
            leeway=CLOCK_DIFFERENCE_SECONDS,
            options={"require": ["exp", "aud", "sub", "tool", "arguments_hash", "key"]},
        )
    except jwt.PyJWTError as error:
        logger.warning("Approval refused: %s", type(error).__name__)
        raise ToolError(NOT_APPROVED) from None

    approved = (claims["sub"], claims["tool"], claims["arguments_hash"], claims["key"])
    if approved != (user_id, tool, hash_arguments(arguments), key):
        logger.warning("Approval refused: it was given for a different request")
        raise ToolError(NOT_APPROVED)
