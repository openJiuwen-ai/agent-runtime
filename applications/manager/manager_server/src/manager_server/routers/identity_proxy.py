"""Management entry point for Identity authentication and directory APIs."""

from fastapi import APIRouter, HTTPException, Request, Response

from manager_server.infrastructure.config import settings
from manager_server.infrastructure.http_relay import encoded_tail, relay

identity_router = APIRouter(prefix="/idp/v1", tags=["Identity"])


@identity_router.api_route(
    "/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
async def relay_identity(request: Request, path: str) -> Response:
    parts = path.split("/")
    if parts[0] not in {"auth", "orgs", "users"} or any(part in {".", ".."} for part in parts):
        raise HTTPException(status_code=404)
    base = settings.manager_web_idp_target.rstrip("/")
    # Use the encoded path so identifiers and OIDC parameters survive the relay.
    tail = encoded_tail(request, b"/idp/v1/", path)
    return await relay(request, f"{base}/v1/{tail}", "identity", identity_base=base)
