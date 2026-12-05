"""Nodum-backed provider for the MCP SDK authorization handlers."""

import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta
from time import time
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import UUID

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import BaseModel
from sqlalchemy import func, select

from app.core.db import async_session_factory
from app.core.redis import redis_control
from app.models.auth import ApiToken, User
from app.services import api_token_service
from app.settings import get_settings

MCP_PATH = "/api/v1/mcp"
OAUTH_PATH = "/api/v1/auth/mcp"
RESOURCE_METADATA_PATH = f"/.well-known/oauth-protected-resource{MCP_PATH}"
ISSUER_METADATA_PATH = f"/.well-known/oauth-authorization-server{OAUTH_PATH}"
CONSENT_PATH = "/mcp/authorize"
MCP_SCOPE = "mcp"
OAUTH_TOKEN_PREFIX = "nodum_mcp_oauth_"
TOKEN_AUTH_METHODS = ["none", "client_secret_post"]
REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_ACCESS_TTL = 900
_GRANT_TTL = 90 * 24 * 60 * 60
_CLIENT_TTL = 365 * 24 * 60 * 60


def oauth_available() -> bool:
    try:
        origin = urlsplit(get_settings().FRONTEND_BASE_URL)
        return bool(
            origin.hostname
            and (
                origin.scheme == "https"
                or (origin.scheme == "http" and origin.hostname in {"localhost", "127.0.0.1", "::1"})
            )
            and origin.path in ("", "/")
            and origin.username is None
            and not origin.query
            and not origin.fragment
        )
    except ValueError:
        return False


def issuer_url() -> str:
    return get_settings().FRONTEND_BASE_URL.rstrip("/") + OAUTH_PATH


def resource_url() -> str:
    return get_settings().FRONTEND_BASE_URL.rstrip("/") + MCP_PATH


def consent_url(request_id: str) -> str:
    return f"{CONSENT_PATH}?{urlencode({'request_id': request_id})}"


def _key(kind: str, secret: str) -> str:
    return f"mcp_oauth:{kind}:{hashlib.sha256(secret.encode()).hexdigest()}"


def _valid_redirect(uri: str) -> bool:
    parsed = urlsplit(uri)
    loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    return bool(
        len(uri) <= 2048
        and parsed.hostname
        and (parsed.scheme == "https" or (parsed.scheme == "http" and loopback))
        and not parsed.fragment
        and parsed.username is None
        and not {"code", "state", "error", "iss"}.intersection(k for k, _ in parse_qsl(parsed.query))
    )


class PendingAuthorization(BaseModel):
    client_id: str
    client_name: str
    params: AuthorizationParams


class OAuthGrant(BaseModel):
    id: UUID
    user_id: UUID
    client_id: str
    resource: str
    expires_at: int


class OAuthAccess(AccessToken):
    grant: OAuthGrant


class StoredRefresh(BaseModel):
    grant: OAuthGrant
    access_key: str


class OAuthRefresh(RefreshToken):
    grant: OAuthGrant
    access_key: str


async def _active(grant: OAuthGrant, *, require_oauth_mode: bool) -> bool:
    if grant.resource != resource_url() or grant.expires_at <= time():
        return False
    query = (
        select(ApiToken.id)
        .join(User, User.id == ApiToken.user_id)
        .where(
            ApiToken.id == grant.id,
            ApiToken.user_id == grant.user_id,
            ApiToken.kind == "mcp",
            ApiToken.revoked_at.is_(None),
            ApiToken.expires_at > func.now(),
            User.is_active.is_(True),
        )
    )
    if require_oauth_mode:
        query = query.where(User.mcp_oauth_enabled.is_(True))
    async with async_session_factory() as db:
        return await db.scalar(query) is not None


class NodumOAuth:
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        raw = await redis_control.get(_key("client", client_id))
        return OAuthClientInformationFull.model_validate_json(raw) if raw else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if client_info.token_endpoint_auth_method not in TOKEN_AUTH_METHODS:
            raise RegistrationError("invalid_client_metadata", "Use none or client_secret_post.")
        redirects = client_info.redirect_uris or []
        if not redirects or len(redirects) > 8 or not all(_valid_redirect(str(uri)) for uri in redirects):
            raise RegistrationError("invalid_redirect_uri", "Use an HTTPS callback or an HTTP loopback callback.")
        if client_info.client_id is None or len(client_info.client_name or "") > 100:
            raise RegistrationError("invalid_client_metadata", "Invalid client identifier or name.")
        fields = {
            "client_id",
            "client_secret",
            "client_secret_expires_at",
            "client_id_issued_at",
            "client_name",
            "redirect_uris",
            "token_endpoint_auth_method",
            "grant_types",
            "response_types",
            "scope",
        }
        await redis_control.set(
            _key("client", client_info.client_id),
            client_info.model_dump_json(include=fields),
            ex=_CLIENT_TTL,
        )

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource not in (None, resource_url()):
            raise AuthorizeError("invalid_target", "This issuer only authorizes the Nodum MCP resource.")
        if not REQUEST_ID_RE.fullmatch(params.code_challenge) or len(params.state or "") > 1024:
            raise AuthorizeError("invalid_request", "Invalid S256 challenge or state.")
        if params.scopes and set(params.scopes) != {MCP_SCOPE}:
            raise AuthorizeError("invalid_scope", "The supported scope is mcp.")
        assert client.client_id is not None  # only registered clients reach the SDK handler
        request_id = secrets.token_urlsafe(32)
        pending = PendingAuthorization(
            client_id=client.client_id, client_name=client.client_name or "MCP client", params=params
        )
        await redis_control.set(_key("pending", request_id), pending.model_dump_json(), ex=600)
        return consent_url(request_id)

    async def pending(self, request_id: str) -> PendingAuthorization | None:
        raw = await redis_control.get(_key("pending", request_id))
        return PendingAuthorization.model_validate_json(raw) if raw else None

    async def complete(self, request_id: str, user_id: UUID, allow: bool) -> str | None:
        raw = await redis_control.getdel(_key("pending", request_id))
        if not raw:
            return None
        pending = PendingAuthorization.model_validate_json(raw)
        params = pending.params
        if not allow:
            return construct_redirect_uri(str(params.redirect_uri), error="access_denied", state=params.state)

        secret = secrets.token_urlsafe(32)
        code = AuthorizationCode(
            code="",  # the plaintext authorization code stays out of Redis
            client_id=pending.client_id,
            subject=str(user_id),
            scopes=[MCP_SCOPE],
            expires_at=time() + 120,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=resource_url(),
        )
        await redis_control.set(_key("code", secret), code.model_dump_json(), ex=120)
        return construct_redirect_uri(str(params.redirect_uri), code=secret, state=params.state)

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        raw = await redis_control.get(_key("code", authorization_code))
        if not raw:
            return None
        code = AuthorizationCode.model_validate_json(raw)
        if code.client_id != client.client_id or code.resource != resource_url():
            return None
        return code.model_copy(update={"code": authorization_code})

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if not await redis_control.getdel(_key("code", authorization_code.code)):
            raise TokenError("invalid_grant", "The authorization code has already been used.")
        assert authorization_code.subject is not None
        now = datetime.now(UTC)
        expires = now + timedelta(seconds=_GRANT_TTL)
        user_id = UUID(authorization_code.subject)
        async with async_session_factory() as db:
            user = await db.get(User, user_id)
            if user is None or not user.is_active:
                raise TokenError("invalid_grant", "The account is unavailable.")
            result = await api_token_service.create_token(
                db, user_id, name=f"OAuth · {client.client_name or 'MCP client'}", expires_at=expires
            )
            if result.data is None:
                raise TokenError("invalid_grant", result.message)
        grant = OAuthGrant(
            id=UUID(result.data["id"]),
            user_id=user_id,
            client_id=authorization_code.client_id,
            resource=resource_url(),
            expires_at=int(expires.timestamp()),
        )
        return await self._issue(grant)

    async def _issue(self, grant: OAuthGrant, previous_access_key: str | None = None) -> OAuthToken:
        remaining = grant.expires_at - int(time())
        if remaining < 1:
            raise TokenError("invalid_grant", "The connection has expired.")
        access = f"{OAUTH_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
        refresh = secrets.token_urlsafe(32)
        access_ttl = min(remaining, _ACCESS_TTL)
        access_key = _key("access", access)
        async with redis_control.pipeline() as pipe:
            if previous_access_key:
                pipe.delete(previous_access_key)
            pipe.set(access_key, grant.model_dump_json(), ex=access_ttl)
            pipe.set(
                _key("refresh", refresh),
                StoredRefresh(grant=grant, access_key=access_key).model_dump_json(),
                ex=remaining,
            )
            await pipe.execute()
        return OAuthToken(access_token=access, refresh_token=refresh, expires_in=access_ttl, scope=MCP_SCOPE)

    async def load_access_token(self, token: str, *, require_oauth_mode: bool = True) -> OAuthAccess | None:
        if not token.startswith(OAUTH_TOKEN_PREFIX):
            return None
        raw = await redis_control.get(_key("access", token))
        if not raw:
            return None
        grant = OAuthGrant.model_validate_json(raw)
        if not await _active(grant, require_oauth_mode=require_oauth_mode):
            return None
        return OAuthAccess(
            token=token,
            client_id=grant.client_id,
            scopes=[MCP_SCOPE],
            subject=str(grant.user_id),
            resource=grant.resource,
            grant=grant,
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str, *, require_oauth_mode: bool = True
    ) -> OAuthRefresh | None:
        raw = await redis_control.get(_key("refresh", refresh_token))
        if not raw:
            return None
        stored = StoredRefresh.model_validate_json(raw)
        grant = stored.grant
        if grant.client_id != client.client_id or not await _active(grant, require_oauth_mode=require_oauth_mode):
            return None
        return OAuthRefresh(
            token=refresh_token,
            client_id=grant.client_id,
            scopes=[MCP_SCOPE],
            expires_at=grant.expires_at,
            subject=str(grant.user_id),
            grant=grant,
            access_key=stored.access_key,
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: OAuthRefresh, scopes: list[str]
    ) -> OAuthToken:
        if not await redis_control.getdel(_key("refresh", refresh_token.token)):
            raise TokenError("invalid_grant", "The refresh token has already been used.")
        return await self._issue(refresh_token.grant, previous_access_key=refresh_token.access_key)

    async def revoke_token(self, token: OAuthAccess | OAuthRefresh) -> None:
        async with async_session_factory() as db:
            await api_token_service.revoke_token(db, token.grant.user_id, token.grant.id)


provider = NodumOAuth()
