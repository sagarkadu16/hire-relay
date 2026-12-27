"""Signs a short-lived proof that the user approved one exact write.

Call this only after the user says yes. The MCP server checks the proof before writing.
"""

import hashlib
import json
import os
import time
from typing import Any

import jwt

LIFETIME_SECONDS = 60  # signed just before the call, so it does not need to last long


def hash_arguments(arguments: dict[str, Any]) -> str:
    """Must match hash_arguments in mcp_server/approval.py, or every approval is refused."""
    text = json.dumps(arguments, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def sign_approval(user_id: str, tool: str, arguments: dict[str, Any], key: str) -> str:
    now = int(time.time())
    claims = {
        "sub": user_id,
        "aud": os.environ["MCP_SERVER_URL"],
        "iat": now,
        "exp": now + LIFETIME_SECONDS,
        "tool": tool,
        "arguments_hash": hash_arguments(arguments),
        "key": key,
    }
    return jwt.encode(claims, os.environ["APPROVAL_SIGNING_KEY"], algorithm="HS256")
