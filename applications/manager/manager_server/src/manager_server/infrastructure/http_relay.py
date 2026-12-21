"""HTTP forwarding for the Manager API and its optional local Web server."""

from __future__ import annotations

import logging
from urllib.parse import quote

import httpx
from fastapi import Request, Response

_HOP_HEADERS = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
})


def _hop_headers(headers: httpx.Headers) -> frozenset[str]:
    return _HOP_HEADERS.union(name.strip().lower() for name in headers.get("connection", "").split(","))


def encoded_tail(request: Request, prefix: bytes, decoded: str) -> str:
    raw = request.scope.get("raw_path", b"")
    if raw.startswith(prefix):
        return raw[len(prefix):].decode("ascii")
    return quote(decoded, safe="/")


async def relay(
    request: Request,
    upstream_url: str,
    tag: str,
    *,
    timeout: float = 30.0,
    follow_redirects: bool = False,
    identity_base: str | None = None,
) -> Response:
    headers = httpx.Headers(request.headers.raw)
    skip = _hop_headers(headers) | {"host", "content-length"}
    outbound = [(name, value) for name, value in headers.multi_items() if name not in skip]
    # Preserve the public authority on both hops of the Identity proxy.
    if request.url.path.startswith("/idp/") and "host" in headers:
        outbound.append(("host", headers["host"]))
    url = httpx.URL(upstream_url).copy_with(query=request.scope["query_string"] or None)
    body = await request.body()
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=follow_redirects) as client:
            upstream = await client.request(request.method, url, content=body, headers=outbound)
    except httpx.HTTPError as exc:
        logging.getLogger(__name__).warning("%s upstream unavailable (%s)", tag, type(exc).__name__)
        return Response(content=f"{tag} relay failed", status_code=502)

    response = Response(content=upstream.content, status_code=upstream.status_code)
    skip = _hop_headers(upstream.headers) | {"content-length", "content-encoding"}
    for name, value in upstream.headers.multi_items():
        if name in skip:
            continue
        if name == "location" and identity_base and value.startswith(f"{identity_base}/"):
            value = value.replace(identity_base, "/idp", 1)
        response.headers.append(name, value)
    return response
