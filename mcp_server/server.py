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
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from mcp_server.api_client import api_get
from mcp_server.approval import require_approval
from mcp_server.audit import audited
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
from mcp_server.sheets import add_rows, has_key
from mcp_server.slack import post_message
from shared.tracing import start_tracing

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
    return await fetch_candidate(candidate_id, current_caller().company_id)


async def fetch_candidate(candidate_id: int, company_id: str) -> CandidateDetail:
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


# Writes that only add something, and that are safe to repeat with the same key.
ADDS_ONCE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)


@mcp.tool(annotations=ADDS_ONCE)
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
    caller = current_caller()
    tool, arguments = "send_slack_message", {"text": text}
    async with audited(caller, tool, f"{len(text)} characters", idempotency_key) as audit:
        require_writer(caller)
        require_approval(approval_token, caller.user_id, tool, arguments, idempotency_key)
        await audit.approved(caller.user_id)
        audit.result = await write_once(
            caller.company_id, idempotency_key, tool, arguments, lambda: post_message(text)
        )
    return WriteResult(status=audit.result)


@mcp.tool(annotations=ADDS_ONCE)
async def add_to_tracking_sheet(
    candidate_ids: Annotated[
        list[Annotated[int, Field(ge=1, le=2_147_483_647)]],
        Field(min_length=1, max_length=20, description="IDs returned by search_candidates."),
    ],
    idempotency_key: IdempotencyKey,
    approval_token: ApprovalToken,
) -> WriteResult:
    """Add candidates to the tracking sheet, one row each.

    Give only IDs, each one once. Names, job titles and dates are looked up for you. The user is
    shown the candidates and must approve them first, so do not ask for permission yourself. The
    status "sent" means the rows were added, and "already_sent" means they were added earlier.
    "unknown" means Google did not confirm it: tell the user to check the sheet, and do not add
    them again.
    """
    caller = current_caller()
    tool, arguments = "add_to_tracking_sheet", {"candidate_ids": candidate_ids}
    async with audited(caller, tool, f"candidates {candidate_ids}", idempotency_key) as audit:
        require_writer(caller)
        require_approval(approval_token, caller.user_id, tool, arguments, idempotency_key)
        await audit.approved(caller.user_id)
        if len(set(candidate_ids)) != len(candidate_ids):
            raise ToolError("The same ID appears twice. Nothing was written. Give each ID once.")

        # Look everyone up before writing, so one wrong ID means that nothing is added.
        people = [await fetch_candidate(id_, caller.company_id) for id_ in candidate_ids]
        rows = [
            [
                person.id,
                person.name,
                person.job_title,
                person.placed_date.isoformat() if person.placed_date else "",
                idempotency_key,
            ]
            for person in people
        ]
        audit.result = await write_once(
            caller.company_id,
            idempotency_key,
            tool,
            arguments,
            lambda: add_rows(rows),
            lambda: has_key(idempotency_key),
        )
    return WriteResult(status=audit.result)


@mcp.resource("recruiting://statuses", mime_type="application/json")
def candidate_statuses() -> list[str]:
    """Every status a candidate can have."""
    return [status.value for status in CandidateStatus]


@mcp.custom_route("/health", methods=["GET"], include_in_schema=False)
async def health(request: Request) -> Response:
    """For Docker and the load balancer. The only address here that needs no token."""
    return JSONResponse({"status": "ok"})


if __name__ == "__main__":
    start_tracing("mcp-server")
    address = urlsplit(SERVER_URL)
    mcp.run(
        transport="streamable-http",
        # Only this machine by default. A container must also listen to the others.
        host=os.environ.get("MCP_HOST", "127.0.0.1"),
        port=address.port or 9000,
        streamable_http_path=address.path,
        # No sessions: each request stands alone and is judged by its own token.
        stateless_http=True,
    )
