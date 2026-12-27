"""A safe, fixed world for the evals: real agent, prompt and MCP tools, fake data and writes.

Import this before anything from agent or mcp_server. It replaces the settings that could reach
real services, and only the model's key still comes from .env.
"""

import os
from datetime import date, timedelta
from typing import Any

os.environ |= {
    "SLACK_WEBHOOK_URL": "https://slack.invalid/evals",
    "GOOGLE_SERVICE_ACCOUNT_FILE": "/nonexistent/evals.json",
    "TRACKING_SHEET_ID": "evals",
    "POSTGRES_DB": "evals_never_connects",
    "MCP_SERVER_URL": "http://localhost:9000/mcp",
    "APPROVAL_SIGNING_KEY": "evals-only-key-that-is-long-enough",
}

import httpx2  # noqa: E402
from mcp.server.auth.middleware.auth_context import auth_context_var  # noqa: E402
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser  # noqa: E402
from mcp.server.auth.provider import AccessToken  # noqa: E402

from api.seed import ACME, TEMPLATES  # noqa: E402
from mcp_server import audit, limits, server  # noqa: E402
from mcp_server.auth import READ_SCOPE, WRITE_SCOPE  # noqa: E402

USER_ID = "eval-user"


def _candidates() -> list[dict[str, Any]]:
    """The same people and IDs that api/seed.py creates for Acme, with dates based on today."""
    today = date.today()
    return [
        {
            "id": number,
            "name": name,
            "job_title": job_title,
            "status": status.value,
            "placed_date": None if days is None else (today - timedelta(days=days)).isoformat(),
            "notes": notes,
        }
        for number, (name, job_title, status, days, notes) in enumerate(ACME, start=1)
    ]


async def fake_api_get(path: str, company_id: str, params: dict[str, Any] | None = None) -> Any:
    """Answers like the recruiting API, for one company."""
    params = params or {}
    people = _candidates()
    if path == "/templates":
        query = params["query"].lower()
        return [
            {"id": number, "name": name, "body": body}
            for number, (name, body) in enumerate(TEMPLATES, start=1)
            if query in name.lower() or query in body.lower()
        ]
    if path == "/candidates":
        if params.get("status") is not None:
            people = [p for p in people if p["status"] == params["status"]]
        if (days := params.get("placed_within_days")) is not None:
            earliest = (date.today() - timedelta(days=days)).isoformat()
            people = [p for p in people if p["placed_date"] and p["placed_date"] >= earliest]
        # Newest placement first, then people without a date. The sort keeps ID order for ties.
        people.sort(key=lambda p: p["placed_date"] or "", reverse=True)
        return people[: params.get("limit", 20)]

    wanted = path.removeprefix("/candidates/")
    for person in people:
        if str(person["id"]) == wanted:
            return person
    request = httpx2.Request("GET", f"http://api.invalid{path}")
    raise httpx2.HTTPStatusError(
        "Not found", request=request, response=httpx2.Response(404, request=request)
    )


async def fake_write_once(*_: Any, **__: Any) -> str:
    """Says the write worked, without calling Slack, Google or the database."""
    return "sent"


def install() -> None:
    server.api_get = fake_api_get
    server.write_once = fake_write_once
    audit._save = lambda entry: None
    limits.CALLS_PER_MINUTE = 100_000  # every run is the same pretend user


def sign_in() -> None:
    """Make this task an Acme recruiter, as the login check would."""
    token = AccessToken(
        token="unused",
        client_id="evals",
        scopes=[READ_SCOPE, WRITE_SCOPE],
        subject=USER_ID,
        claims={"cognito:groups": ["recruiter", "company-acme"]},
    )
    auth_context_var.set(AuthenticatedUser(token))
