"""Checks that the caller is the MCP server, then says which company the request is for."""

import os
import secrets
from typing import Annotated

from fastapi import Depends, Header, HTTPException

import api.db  # noqa: F401  (loads .env)

SERVICE_KEY = os.environ.get("SERVICE_KEY", "")
if not SERVICE_KEY:
    # Refuse to start, because an empty key would match an empty header.
    raise RuntimeError("SERVICE_KEY is not set")


def get_company_id(
    x_service_key: Annotated[str, Header()] = "",
    x_company_id: Annotated[str, Header()] = "",
) -> str:
    # compare_digest takes the same time however many characters match.
    if not secrets.compare_digest(x_service_key.encode(), SERVICE_KEY.encode()):
        raise HTTPException(401, "Invalid service key")
    if not x_company_id:
        raise HTTPException(400, "X-Company-ID header is required")
    return x_company_id


CompanyId = Annotated[str, Depends(get_company_id)]
