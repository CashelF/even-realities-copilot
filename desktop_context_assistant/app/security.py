from __future__ import annotations

import hmac
import ipaddress

from fastapi import HTTPException, Request, WebSocket, status
from fastapi.security.utils import get_authorization_scheme_param

from .config import Settings


def _valid_token(provided: str | None, expected: str) -> bool:
    if not provided:
        return False
    return hmac.compare_digest(provided, expected)


def _extract_bearer(authorization: str | None) -> str | None:
    scheme, token = get_authorization_scheme_param(authorization)
    if scheme.lower() != "bearer":
        return None
    return token


def verify_request_auth(request: Request, settings: Settings) -> None:
    token = _extract_bearer(request.headers.get("authorization"))
    if not _valid_token(token, settings.auth_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing or invalid bearer token",
        )
    if not is_allowed_client(request.client.host if request.client else None, settings):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="client is outside the trusted tailnet",
        )


async def verify_websocket_auth(websocket: WebSocket, settings: Settings) -> bool:
    token = _extract_bearer(websocket.headers.get("authorization"))
    token = token or websocket.query_params.get("token")
    if not _valid_token(token, settings.auth_token):
        await websocket.close(code=4401, reason="missing or invalid bearer token")
        return False
    client_host = websocket.client.host if websocket.client else None
    if not is_allowed_client(client_host, settings):
        await websocket.close(code=4403, reason="client is outside the trusted tailnet")
        return False
    return True


def is_allowed_client(host: str | None, settings: Settings) -> bool:
    if not settings.enforce_tailscale_clients:
        return True
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    try:
        network = ipaddress.ip_network(settings.trusted_tailscale_cidr, strict=False)
    except ValueError:
        return False
    return ip in network

