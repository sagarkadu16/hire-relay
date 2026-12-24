"""MCP server for the recruiting API.

Try it in Inspector: uv run mcp dev mcp_server/server.py
Never print() here: over stdio, standard output carries the MCP messages.
"""

from typing import Annotated

import httpx2
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from mcp_server.api_client import api_get
from mcp_server.models import CandidateDetail, CandidateList, CandidateStatus, TemplateList

mcp = MCPServer("Recruiting Assistant")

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
    try:
        row = await api_get(f"/candidates/{candidate_id}")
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
    return TemplateList(templates=await api_get("/templates", {"query": query}))


@mcp.resource("recruiting://statuses", mime_type="application/json")
def candidate_statuses() -> list[str]:
    """Every status a candidate can have."""
    return [status.value for status in CandidateStatus]


if __name__ == "__main__":
    mcp.run()
