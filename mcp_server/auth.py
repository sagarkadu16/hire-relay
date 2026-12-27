"""Who is calling, which company they belong to, and whether they may write.

Cognito decides who someone is. This file decides what they may do.
"""

import asyncio
import logging
import os
from dataclasses import dataclass

import jwt
from dotenv import load_dotenv
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver.exceptions import ToolError

from mcp_server.limits import check_rate

logger = logging.getLogger(__name__)

load_dotenv()

SERVER_URL = os.environ.get("MCP_SERVER_URL", "http://localhost:9000/mcp")
# Cognito names a scope after the server it belongs to.
READ_SCOPE = f"{SERVER_URL}/read"
WRITE_SCOPE = f"{SERVER_URL}/write"
RECRUITER_GROUP = "recruiter"
COMPANY_GROUP_PREFIX = "company-"


class CognitoTokenVerifier:
    """Accepts only access tokens that our user pool issued to our app."""

    def __init__(self, region: str, user_pool_id: str, client_id: str) -> None:
        self.issuer = f"https://cognito-idp.{region}.amazonaws.com/{user_pool_id}"
        self.client_id = client_id
        # Downloads Cognito's public keys when first needed, then caches them.
        self.keys = jwt.PyJWKClient(f"{self.issuer}/.well-known/jwks.json", timeout=5)

    async def verify_token(self, token: str) -> AccessToken | None:
        """Return the token's details, or None, which the SDK turns into a 401."""
        try:
            # The key lookup may use the network, so keep it off the event loop.
            key = await asyncio.to_thread(self.keys.get_signing_key_from_jwt, token)
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],  # never let the token choose its own algorithm
                issuer=self.issuer,
                options={
                    "require": ["exp", "iss", "sub", "client_id", "token_use"],
                    # The SDK compares the audience, because validate_token_resource is on.
                    "verify_aud": False,
                },
            )
        except jwt.PyJWTError as error:
            # Log the reason, never the token.
            logger.warning("Token refused: %s", type(error).__name__)
            return None

        if claims["token_use"] != "access" or claims["client_id"] != self.client_id:
            logger.warning("Token refused: not an access token for our app")
            return None

        audience = claims.get("aud")
        return AccessToken(
            token=token,
            client_id=claims["client_id"],
            scopes=claims.get("scope", "").split(),
            expires_at=claims["exp"],
            resource=audience if isinstance(audience, str) else None,
            subject=claims["sub"],
            claims=claims,
        )


@dataclass(frozen=True)
class Caller:
    user_id: str
    company_id: str
    can_write: bool


def current_caller() -> Caller:
    """The signed-in user behind this request, taken only from their verified token.

    Every tool calls this once, so it also counts the call towards the user's limit.
    """
    token = get_access_token()
    if token is None or token.subject is None:
        # Only possible without HTTP login, for example over stdio.
        raise ToolError("Sign-in is required. Connect to this server over HTTP.")
    check_rate(token.subject)

    groups = (token.claims or {}).get("cognito:groups", [])
    companies = [
        group.removeprefix(COMPANY_GROUP_PREFIX)
        for group in groups
        if group.startswith(COMPANY_GROUP_PREFIX)
    ]
    if len(companies) != 1 or not companies[0]:
        # Refuse instead of guessing, which could show the wrong company's data.
        raise ToolError(
            "This account must belong to exactly one company. "
            "Tell the user to contact their administrator."
        )
    return Caller(
        user_id=token.subject,
        company_id=companies[0],
        # The scope limits the app and the group limits the person. Writing needs both.
        can_write=WRITE_SCOPE in token.scopes and RECRUITER_GROUP in groups,
    )


def require_writer(caller: Caller | None = None) -> Caller:
    """Every write tool calls this before doing anything else."""
    caller = caller or current_caller()
    if not caller.can_write:
        raise ToolError("This user may only read. Tell them a recruiter must do this.")
    return caller
