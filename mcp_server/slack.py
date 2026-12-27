"""Posts to one Slack channel through an incoming webhook."""

import html
import logging
import os

import httpx2
from dotenv import load_dotenv

from mcp_server.db import WriteStatus

load_dotenv()

logger = logging.getLogger(__name__)

# Anyone who has this URL can post, so treat it like a password.
WEBHOOK_URL = os.environ["SLACK_WEBHOOK_URL"]
TIMEOUT_SECONDS = 10

# At INFO level the HTTP client logs every full URL, which would put the webhook in our logs.
logging.getLogger("httpx2").setLevel(logging.WARNING)


async def post_message(text: str) -> WriteStatus:
    """Post once and never retry, because a webhook cannot tell us if a lost request arrived."""
    # Slack reads <...> as links and as mentions such as <!channel>. Escaping makes the channel
    # see the same characters that the user approved.
    body = {"text": html.escape(text, quote=False)}
    try:
        async with httpx2.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            response = await client.post(WEBHOOK_URL, json=body)
    except (httpx2.ConnectError, httpx2.ConnectTimeout) as error:
        logger.error("Slack message not sent (%s)", type(error).__name__)
        return WriteStatus.FAILED  # never connected, so Slack cannot have received it
    except httpx2.TransportError as error:
        logger.error("Slack message may have been sent (%s)", type(error).__name__)
        return WriteStatus.UNKNOWN

    if response.status_code == 200:
        return WriteStatus.SENT
    logger.error("Slack replied HTTP %s", response.status_code)
    # A 5xx can happen after Slack accepted the message. Anything else is a clear refusal.
    return WriteStatus.UNKNOWN if response.status_code >= 500 else WriteStatus.FAILED
