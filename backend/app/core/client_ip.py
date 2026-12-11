"""The address of the browser behind Cloudflare and NGINX.

In production a request travels Cloudflare -> NGINX on the server (no real_ip module, so it sets
X-Real-IP to Cloudflare's edge address) -> the pod via a NodePort. uvicorn only trusts proxy
headers from 127.0.0.1, so `request.client.host` is NGINX's address for every request.

The visitor's own address is in CF-Connecting-IP, which Cloudflare sets (and overwrites if a
client sends one). The headers are only believed when the request reaches the app from a
trusted proxy (TASKS_TRUSTED_PROXIES: private and loopback networks by default, since the pod is
only reachable through NGINX on the LAN). Someone who reaches NGINX without going through
Cloudflare could still choose CF-Connecting-IP; that only lets them pick their bucket in the
per-address limit, and the per-email budget (app/core/rate_limit.py) does not depend on it.
"""

from __future__ import annotations

import ipaddress

from fastapi import Request

from app.config import settings

FORWARD_HEADERS = ("cf-connecting-ip", "x-real-ip")


def _parse(value: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not value:
        return None
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def _trusted(peer: ipaddress.IPv4Address | ipaddress.IPv6Address | None) -> bool:
    return peer is not None and any(peer in net for net in settings.trusted_proxy_networks)


def client_ip(request: Request) -> str:
    """The client's address as a string; IPv6 is reduced to its /64 (one household or host)."""
    peer = _parse(request.client.host if request.client else None)
    addr = peer
    if _trusted(peer):
        for header in FORWARD_HEADERS:
            forwarded = _parse(request.headers.get(header))
            if forwarded is not None:
                addr = forwarded
                break
    if addr is None:
        return "unknown"
    if addr.version == 6:
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)
