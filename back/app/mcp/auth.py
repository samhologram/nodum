"""Authenticate the MCP transport in the configured credential mode."""

from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from app.core.db import async_session_factory
from app.mcp.oauth import RESOURCE_METADATA_PATH, provider
from app.services import api_token_service
from app.settings import get_settings

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]

USER_ID_KEY = "nodum_user_id"


async def _reject(send: Send, status: int, body: bytes) -> None:
    settings = get_settings()
    challenge = 'Bearer realm="nodum-mcp"'
    if settings.MCP_OAUTH_ENABLED:
        origin = settings.FRONTEND_BASE_URL.rstrip("/")
        challenge += f', resource_metadata="{origin}{RESOURCE_METADATA_PATH}", scope="mcp"'
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"www-authenticate", challenge.encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class BearerTokenGate:
    def __init__(self, app: Callable[[Scope, Receive, Send], Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        header = ""
        for name, value in scope.get("headers", []):
            if name.lower() == b"authorization":
                header = value.decode("latin-1")
                break
        scheme, _, token = header.partition(" ")
        token = token.strip()
        oauth_enabled = get_settings().MCP_OAUTH_ENABLED
        user_id = None
        if scheme.lower() == "bearer" and token:
            if oauth_enabled:
                access = await provider.load_access_token(token)
                if access is not None:
                    user_id = access.grant.user_id
            else:
                async with async_session_factory() as db:
                    identity = await api_token_service.verify_token(db, token)
                if identity is not None:
                    user_id = identity.user_id
        if user_id is None:
            message = (
                b'{"error":{"code":"unauthorized","message":"Connect through Nodum MCP OAuth."}}'
                if oauth_enabled
                else b'{"error":{"code":"unauthorized","message":"Send your MCP token as Authorization: Bearer <token>."}}'
            )
            await _reject(send, 401, message)
            return
        scope.setdefault("state", {})[USER_ID_KEY] = user_id
        await api_token_service.mark_verified(token)
        await self.app(scope, receive, send)
