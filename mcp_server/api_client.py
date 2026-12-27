"""Read-only calls to the recruiting API, with a timeout and safe retries."""

import asyncio
import logging
import os
from typing import Any

import httpx2
from dotenv import load_dotenv
from mcp.server.mcpserver.exceptions import ToolError

from shared.tracing import tracer

load_dotenv()

logger = logging.getLogger(__name__)

API_URL = os.environ.get("API_URL", "http://127.0.0.1:8000")
SERVICE_KEY = os.environ["SERVICE_KEY"]

TIMEOUT_SECONDS = 5
RETRY_DELAYS = (0.5, 1.0)  # two retries, waiting longer before the second
RETRY_STATUSES = {502, 503, 504}  # temporary faults; a 4xx would fail the same way again

# The model reads this, so it says what to do next and reveals nothing internal.
UNAVAILABLE = (
    "The recruiting service is not responding. Do not call it again now. "
    "Tell the user it is unavailable and to try again in a few minutes."
)


@tracer.start_as_current_span("recruiting API")
async def api_get(path: str, company_id: str, params: dict[str, Any] | None = None) -> Any:
    """GET a path and return its JSON. Retrying is safe because a read changes nothing.

    company_id must come from the caller's verified token, never from the model.

    Raises ToolError if the API stays unavailable, and HTTPStatusError for other failures.
    """
    headers = {"X-Service-Key": SERVICE_KEY, "X-Company-ID": company_id}
    # Leave out unset filters, so they are not sent as empty strings.
    params = {name: value for name, value in (params or {}).items() if value is not None}

    async with httpx2.AsyncClient(
        base_url=API_URL, headers=headers, timeout=TIMEOUT_SECONDS
    ) as client:
        # The final None means "no retries left".
        for delay in (*RETRY_DELAYS, None):
            try:
                response = await client.get(path, params=params)
            except httpx2.TransportError as error:  # timeouts and connection failures
                reason = type(error).__name__
            else:
                if response.status_code not in RETRY_STATUSES:
                    response.raise_for_status()
                    return response.json()
                reason = f"HTTP {response.status_code}"

            if delay is not None:
                logger.warning("GET %s failed (%s), retrying in %ss", path, reason, delay)
                await asyncio.sleep(delay)

    logger.error("GET %s failed (%s), no retries left", path, reason)
    raise ToolError(UNAVAILABLE)
