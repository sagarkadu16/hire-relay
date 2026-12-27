"""MCP server for the recruiting API.

Run: uv run python -m mcp_server.server
Every request needs a Cognito access token. Try it with: uv run python -m agent.login
"""

import os
from typing import Annotated
from urllib.parse import urlsplit

import httpx2
from dotenv import load_dotenv
from mcp.server import MCPServer
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from mcp_server.api_client import api_get
from mcp_server.approval import require_approval
from mcp_server.auth import (
    READ_SCOPE,
    SERVER_URL,
    WRITE_SCOPE,
    CognitoTokenVerifier,
    current_caller,
    require_writer,
)
from mcp_server.models import (
    CandidateDetail,
    CandidateList,
    CandidateStatus,
    TemplateList,
    WriteResult,
)
from mcp_server.outbox import write_once
from mcp_server.slack import post_message

load_dotenv()

token_verifier = CognitoTokenVerifier(
    region=os.environ["COGNITO_REGION"],
    user_pool_id=os.environ["COGNITO_USER_POOL_ID"],
    client_id=os.environ["COGNITO_CLIENT_ID"],
)

mcp = MCPServer(
    "Recruiting Assistant",
    token_verifier=token_verifier,
    auth=AuthSettings(
        issuer_url=token_verifier.issuer,
        resource_server_url=SERVER_URL,
        required_scopes=[READ_SCOPE],
        scopes_supported=[READ_SCOPE, WRITE_SCOPE],
        validate_token_resource=True,  # the token's audience must be this server
    ),
)

# A hint that lets apps skip confirmation prompts. It does not block writes by itself.
READ_ONLY = ToolAnnotations(read_only_hint=True)


@mcp.tool(annotations=READ_ONLY)
async def search_candidates(
    status: Annotated[
        CandidateStatus | None, Field(description="Only candidates at this stage.")
    ] = None,
    placed_within_days: Annotated[
        int | None,
        Field(ge=0, le=3650, description="Only candidates placed in the last N days."),
    ] = None,
    limit: Annotated[int, Field(ge=1, le=20, description="Most candidates to return.")] = 20,
) -> CandidateList:
    """Find candidates by stage or by how recently they were placed.

    Use this for questions about groups of candidates. For "placed this week", set
    placed_within_days to 7. Leave a filter out to include everyone. Results are ordered by
    most recently placed first. An empty list means nobody matched. If you get exactly `limit`
    results, there may be more. Results leave out notes.
    """
    rows = await api_get(
        "/candidates",
        current_caller().company_id,
        {"status": status, "placed_within_days": placed_within_days, "limit": limit},
    )
    return CandidateList(candidates=rows)


@mcp.tool(annotations=READ_ONLY)
async def get_candidate(
    candidate_id: Annotated[
        int, Field(ge=1, le=2_147_483_647, description="An ID returned by search_candidates.")
    ],
) -> CandidateDetail:
    """Get one candidate's full record, including notes.

    Use this when you need details that search_candidates leaves out. If you only know a name,
    find the ID with search_candidates first. Never guess an ID.
    """
    company_id = current_caller().company_id
    try:
        row = await api_get(f"/candidates/{candidate_id}", company_id)
    except httpx2.HTTPStatusError as error:
        if error.response.status_code != 404:
            raise  # Our fault, not the model's: it sees a generic error and we get the log.
        raise ToolError(
            f"No candidate has ID {candidate_id}. Use search_candidates to find the right ID."
        ) from error
    return CandidateDetail.model_validate(row)


@mcp.tool(annotations=READ_ONLY)
async def search_templates(
    query: Annotated[
        str,
        Field(min_length=1, max_length=100, description="A short phrase, such as check-in."),
    ],
) -> TemplateList:
    """Find message templates whose name or text contains the query, ignoring case.

    Returns up to 20 matches. If more than one fits, ask the user which to use instead of
    choosing. If none match, try a shorter query.
    """
    rows = await api_get("/templates", current_caller().company_id, {"query": query})
    return TemplateList(templates=rows)


# Write tools take these two as well. The agent fills them in and hides them from the model.
IdempotencyKey = Annotated[
    str, Field(min_length=1, max_length=100, description="Unique to one approved write.")
]
ApprovalToken = Annotated[
    str, Field(max_length=4096, description="Signed proof that the user approved this write.")
]


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True
    )
)
async def send_slack_message(
    text: Annotated[
        str, Field(min_length=1, max_length=3000, description="The final message, word for word.")
    ],
    idempotency_key: IdempotencyKey,
    approval_token: ApprovalToken,
) -> WriteResult:
    """Post a message to the hiring channel in Slack.

    Write the complete message, with no {blanks} left in it. The user is shown the exact text
    and must approve it before it is posted, so do not ask for permission yourself. The status
    "sent" means it was posted, and "already_sent" means it was posted earlier. "unknown" means
    Slack did not confirm it: tell the user to check the channel, and do not send it again.
    """
    caller = require_writer()
    tool, arguments = "send_slack_message", {"text": text}
    require_approval(approval_token, caller.user_id, tool, arguments, idempotency_key)
    status = await write_once(
        caller.company_id, idempotency_key, tool, arguments, lambda: post_message(text)
    )
    return WriteResult(status=status)


@mcp.resource("recruiting://statuses", mime_type="application/json")
def candidate_statuses() -> list[str]:
    """Every status a candidate can have."""
    return [status.value for status in CandidateStatus]


if __name__ == "__main__":
    address = urlsplit(SERVER_URL)
    mcp.run(
        transport="streamable-http",
        host="127.0.0.1",
        port=address.port or 9000,
        streamable_http_path=address.path,
        # No sessions: each request stands alone and is judged by its own token.
        stateless_http=True,
    )
