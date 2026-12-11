"""app.core.client_ip: which address the login limiter keys on."""

from __future__ import annotations

from starlette.requests import Request

from app.core.client_ip import client_ip


def _request(peer: str | None, headers: dict[str, str] | None = None) -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/auth/login",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": (peer, 1234) if peer else None,
    }
    return Request(scope)


def test_cloudflare_header_is_used_behind_the_lan_proxy():
    r = _request("192.168.1.179", {"CF-Connecting-IP": "203.0.113.7", "X-Real-IP": "172.68.1.1"})
    assert client_ip(r) == "203.0.113.7"


def test_x_real_ip_when_cloudflare_header_is_absent():
    r = _request("10.42.0.1", {"X-Real-IP": "198.51.100.4"})
    assert client_ip(r) == "198.51.100.4"


def test_headers_from_an_untrusted_peer_are_ignored():
    r = _request("203.0.113.50", {"CF-Connecting-IP": "1.2.3.4"})
    assert client_ip(r) == "203.0.113.50"


def test_garbage_header_falls_back_to_the_peer():
    r = _request("127.0.0.1", {"CF-Connecting-IP": "not-an-ip"})
    assert client_ip(r) == "127.0.0.1"


def test_ipv6_is_grouped_by_64():
    r1 = _request("::1", {"CF-Connecting-IP": "2001:db8:1:2::abcd"})
    r2 = _request("::1", {"CF-Connecting-IP": "2001:db8:1:2:ffff::1"})
    assert client_ip(r1) == client_ip(r2) == "2001:db8:1:2::/64"


def test_no_peer_at_all():
    assert client_ip(_request(None)) == "unknown"
