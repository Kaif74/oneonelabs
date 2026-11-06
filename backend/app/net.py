"""Outbound URL validation shared by webhooks, tools, and ingestion.

Any server-side fetch must refuse loopback, link-local, and private network
destinations unless the deployment explicitly opts in with
``ONEONE_ALLOW_PRIVATE_WEBHOOKS``. This is the SSRF boundary for the service.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


class UrlPolicyError(ValueError):
    """The URL is malformed or points at a disallowed network destination."""


def is_private_host(hostname: str) -> bool:
    lowered = hostname.lower()
    if lowered in {"localhost", "localhost.localdomain"} or lowered.endswith(".local"):
        return True
    try:
        addresses = socket.getaddrinfo(hostname, None)
    except socket.gaierror:
        return False
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address[4][0])
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
        ):
            return True
    return False


def ensure_http_url(url: str, *, label: str = "URL") -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise UrlPolicyError(f"{label} must be an absolute http(s) URL")
    return url


def ensure_allowed_url(
    url: str,
    *,
    allow_private: bool,
    label: str = "URL",
) -> str:
    ensure_http_url(url, label=label)
    hostname = urlparse(url).hostname or ""

    if not allow_private and is_private_host(hostname):
        raise UrlPolicyError(
            f"Private and loopback {label.lower()} destinations are disabled in this environment"
        )
    return url
