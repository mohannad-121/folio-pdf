"""Outbound-request safety (SSRF protection) shared by every server-side fetch.

Used by ``POST /api/files/from-url`` (downloading a document the user points at) and by job
webhooks (POSTing a finished job to a ``callback_url``). The rules are the same for both:

* ``http`` / ``https`` only, no credentials in the URL;
* every hostname is resolved *before* connecting and the caller connects to that vetted IP (with
  the real host carried in ``Host`` / SNI), so DNS rebinding cannot swap in a private address;
* private, loopback, link-local, multicast, reserved, carrier-grade NAT and other non-global
  addresses are refused, including IPv4 addresses hidden in IPv4-mapped / 6to4 / Teredo IPv6;
* ``localhost`` and the ``.localhost`` / ``.local`` / ``.internal`` suffixes are refused without
  a lookup.

Errors are raised as :class:`UnsafeURL` (a ``ValueError``); HTTP layers turn them into 400s.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable

import httpx

_LOCAL_SUFFIXES = (".localhost", ".local", ".internal")

Resolver = Callable[[str], list[str]]


class UnsafeURL(ValueError):
    """The URL is malformed or points somewhere the server must not connect to."""


def resolve_host(host: str) -> list[str]:
    """All addresses ``host`` resolves to (sorted, de-duplicated)."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise UnsafeURL(f"Could not resolve {host}") from e
    return sorted({str(i[4][0]) for i in infos})


def is_public_address(ip: str) -> bool:
    """True when ``ip`` is a globally routable unicast address.

    ``is_global`` also rules out ranges that ``is_private`` misses, such as carrier-grade NAT
    (100.64.0.0/10). IPv4-mapped, 6to4 and Teredo addresses are judged by the IPv4 address they carry.
    """
    try:
        addr = ipaddress.ip_address(ip.strip("[]"))
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if isinstance(addr, ipaddress.IPv6Address) and addr.sixtofour is not None:
        addr = addr.sixtofour
    if isinstance(addr, ipaddress.IPv6Address) and addr.teredo is not None:
        addr = addr.teredo[1]
    return addr.is_global and not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or (isinstance(addr, ipaddress.IPv6Address) and addr.is_site_local)
    )


def parse_url(raw: str) -> httpx.URL:
    """Syntactic checks only (scheme, host, no credentials). No DNS lookup."""
    try:
        url = httpx.URL(raw.strip())
    except Exception as e:  # noqa: BLE001 - httpx raises several error types
        raise UnsafeURL("Invalid URL") from e
    if url.scheme not in ("http", "https"):
        raise UnsafeURL("Only http:// and https:// URLs are allowed")
    if not url.host:
        raise UnsafeURL("Invalid URL")
    if url.userinfo:
        raise UnsafeURL("URLs with credentials are not allowed")
    return url


def check_url(raw: str, resolve: Resolver = resolve_host) -> tuple[httpx.URL, str]:
    """Validate a URL for a server-side request. Returns (parsed URL, public IP to connect to)."""
    url = parse_url(raw)
    host = url.host.strip("[]")
    try:
        ipaddress.ip_address(host)
        ips = [host]
    except ValueError:
        low = host.lower().rstrip(".")
        if low == "localhost" or low.endswith(_LOCAL_SUFFIXES):
            raise UnsafeURL("URL points to a private or local address") from None
        ips = resolve(host)
    if not ips or not all(is_public_address(ip) for ip in ips):
        raise UnsafeURL("URL points to a private or local address")
    return url, ips[0]


def pinned_request_args(url: httpx.URL, ip: str) -> tuple[httpx.URL, dict[str, str], dict[str, str]]:
    """(target URL connecting to ``ip``, Host header, request extensions carrying the SNI name)."""
    target = url.copy_with(host=ip)
    return target, {"Host": url.netloc.decode()}, {"sni_hostname": url.host}
