"""MCP tokens — the credential an AI client sends to /api/v1/mcp.

Session-authenticated (this is the settings screen); the tokens themselves are
minted here, shown once, listed with a hint, and revoked. The MCP endpoint
itself is mounted separately (app/mcp) and never touches the session.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field, StrictBool

from app.dependencies.auth import CurrentUserId
from app.dependencies.db import SessionDep
from app.mcp.oauth import oauth_available
from app.services import api_token_service
from app.settings import get_settings

router = APIRouter()


class TokenCreateRequest(BaseModel):
    name: str = Field(default="", max_length=100)


class McpModeRequest(BaseModel):
    oauth_enabled: StrictBool


@router.patch("/settings")
async def update_mode(body: McpModeRequest, user_id: CurrentUserId, db: SessionDep) -> dict[str, Any]:
    if body.oauth_enabled and not oauth_available():
        raise HTTPException(
            status_code=400, detail="MCP OAuth requires a public HTTPS origin or a loopback development origin."
        )
    updated = (await api_token_service.set_mcp_oauth_mode(db, user_id, body.oauth_enabled)).unwrap()
    return {"data": {"oauth_enabled": updated}}


@router.get("")
async def list_tokens(user_id: CurrentUserId, db: SessionDep) -> dict[str, Any]:
    """Your MCP tokens (never the token values) plus the endpoint URL to configure."""
    settings = get_settings()
    tokens = (await api_token_service.list_tokens(db, user_id)).unwrap()
    enabled = await api_token_service.mcp_oauth_mode(db, user_id)
    if enabled:
        now = datetime.now(UTC)
        tokens = [
            token
            for token in tokens
            if not token["revoked_at"] and token.get("expires_at") and datetime.fromisoformat(token["expires_at"]) > now
        ]
    else:
        tokens = [token for token in tokens if token.get("expires_at") is None]
    # The MCP endpoint lives beside the API on the site's public origin — the
    # one the app itself is served from (FRONTEND_BASE_URL, required in every
    # deployment; in dev it is the Next origin, whose rewrite proxies /api).
    # Not the request's headers: X-Forwarded-Proto is whatever the last hop
    # says, which behind an upstream TLS terminator is "http".
    origin = settings.FRONTEND_BASE_URL.rstrip("/")
    return {
        "data": {
            "tokens": tokens,
            "endpoint": f"{origin}/api/v1/mcp",
            "oauth_enabled": enabled,
            "oauth_available": oauth_available(),
        }
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_token(body: TokenCreateRequest, user_id: CurrentUserId, db: SessionDep) -> dict[str, Any]:
    """Mint a token. The plaintext is in this response and nowhere else, ever."""
    return {"data": (await api_token_service.create_token(db, user_id, name=body.name)).unwrap()}


@router.delete("/{token_id}")
async def revoke_token(token_id: UUID, user_id: CurrentUserId, db: SessionDep) -> dict[str, Any]:
    """Revoke a token — clients holding it stop working on their next call."""
    return {"data": (await api_token_service.revoke_token(db, user_id, token_id)).unwrap()}
