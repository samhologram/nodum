"""OAuth 2.1 discovery, SDK protocol endpoints and Nodum consent."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from mcp.server.auth.handlers.authorize import AuthorizationHandler
from mcp.server.auth.handlers.register import RegistrationHandler
from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.middleware.client_auth import AuthenticationError, ClientAuthenticator
from mcp.server.auth.routes import build_metadata, validate_issuer_url
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import ProtectedResourceMetadata
from pydantic import AnyHttpUrl, BaseModel, StringConstraints

from app.dependencies.auth import CurrentUserId
from app.dependencies.db import SessionDep
from app.mcp.oauth import (
    ISSUER_METADATA_PATH,
    MCP_SCOPE,
    OAUTH_PATH,
    RESOURCE_METADATA_PATH,
    TOKEN_AUTH_METHODS,
    issuer_url,
    oauth_available,
    provider,
    resource_url,
)
from app.services import api_token_service


def _require_oauth() -> None:
    if not oauth_available():
        raise HTTPException(status_code=404, detail="MCP OAuth is disabled.")


router = APIRouter(prefix=OAUTH_PATH, dependencies=[Depends(_require_oauth)], include_in_schema=False)
discovery = APIRouter(dependencies=[Depends(_require_oauth)], include_in_schema=False)
_registration = ClientRegistrationOptions(enabled=True, valid_scopes=[MCP_SCOPE], default_scopes=[MCP_SCOPE])
_revocation = RevocationOptions(enabled=True)
_authenticator = ClientAuthenticator(provider)
_no_store = {"Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "no-referrer"}

RequestId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")]


class ConsentDecision(BaseModel):
    decision: Literal["allow", "deny"]


@discovery.get(ISSUER_METADATA_PATH)
async def authorization_metadata() -> Response:
    issuer = AnyHttpUrl(issuer_url())
    validate_issuer_url(issuer)
    metadata = build_metadata(issuer, None, _registration, _revocation)
    metadata.token_endpoint_auth_methods_supported = TOKEN_AUTH_METHODS
    metadata.revocation_endpoint_auth_methods_supported = metadata.token_endpoint_auth_methods_supported
    return JSONResponse(metadata.model_dump(mode="json", exclude_none=True))


@discovery.get(RESOURCE_METADATA_PATH)
@discovery.get("/.well-known/oauth-protected-resource")
async def protected_resource() -> Response:
    metadata = ProtectedResourceMetadata(
        resource=AnyHttpUrl(resource_url()),
        authorization_servers=[AnyHttpUrl(issuer_url())],
        scopes_supported=[MCP_SCOPE],
        resource_name="Nodum MCP",
    )
    return JSONResponse(metadata.model_dump(mode="json", exclude_none=True))


@router.get("/authorize")
async def authorize(request: Request) -> Response:
    if (
        len(request.query_params.multi_items()) != len(request.query_params)
        or request.query_params.get("code_challenge_method") != "S256"
    ):
        return JSONResponse({"error": "invalid_request"}, status_code=400, headers=_no_store)
    response = await AuthorizationHandler(provider).handle(request)
    response.headers.update(_no_store)
    return response


@router.post("/token")
async def token(request: Request) -> Response:
    form = await request.form()
    if len(form.multi_items()) != len(form):
        return JSONResponse({"error": "invalid_request"}, status_code=400, headers=_no_store)
    if form.get("resource") not in (None, resource_url()):
        return JSONResponse({"error": "invalid_target"}, status_code=400, headers=_no_store)
    if form.get("grant_type") == "authorization_code":
        verifier = form.get("code_verifier")
        if (
            not isinstance(verifier, str)
            or not 43 <= len(verifier) <= 128
            or not all(char.isascii() and (char.isalnum() or char in "-._~") for char in verifier)
        ):
            return JSONResponse({"error": "invalid_request"}, status_code=400, headers=_no_store)
    return await TokenHandler(provider, _authenticator).handle(request)


@router.post("/register")
async def register(request: Request) -> Response:
    response = await RegistrationHandler(provider, _registration).handle(request)
    response.headers.update(_no_store)
    return response


@router.post("/revoke")
async def revoke(request: Request) -> Response:
    form = await request.form()
    value = form.get("token")
    if not isinstance(value, str) or not value or len(form.multi_items()) != len(form):
        return JSONResponse({"error": "invalid_request"}, status_code=400, headers=_no_store)
    try:
        client = await _authenticator.authenticate_request(request)
    except AuthenticationError:
        return JSONResponse({"error": "invalid_client"}, status_code=401, headers=_no_store)
    access = await provider.load_access_token(value, require_oauth_mode=False)
    if access is not None and access.client_id == client.client_id:
        await provider.revoke_token(access)
    elif refresh := await provider.load_refresh_token(client, value, require_oauth_mode=False):
        await provider.revoke_token(refresh)
    return Response(headers=_no_store)


@router.get("/requests/{request_id}")
async def get_consent(request_id: RequestId, user_id: CurrentUserId, db: SessionDep) -> Response:
    pending = await provider.pending(request_id)
    if pending is None:
        raise HTTPException(
            status_code=404, detail="This authorization request expired. Reconnect from your MCP client."
        )
    return JSONResponse(
        {
            "data": {
                "client_name": pending.client_name,
                "redirect_host": pending.params.redirect_uri.host,
                "oauth_enabled": await api_token_service.mcp_oauth_mode(db, user_id),
            }
        },
        headers=_no_store,
    )


@router.post("/requests/{request_id}")
async def complete_consent(
    request_id: RequestId, body: ConsentDecision, user_id: CurrentUserId, db: SessionDep
) -> Response:
    if body.decision == "allow" and not await api_token_service.mcp_oauth_mode(db, user_id):
        raise HTTPException(status_code=403, detail="Enable OAuth in Settings > MCP before approving access.")
    redirect = await provider.complete(request_id, user_id, allow=body.decision == "allow")
    if redirect is None:
        raise HTTPException(
            status_code=404, detail="This authorization request expired. Reconnect from your MCP client."
        )
    return JSONResponse({"data": {"redirect_uri": redirect}}, headers=_no_store)
