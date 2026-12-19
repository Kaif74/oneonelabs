"""Outbound URL validation shared by webhooks, tools, and ingestion.

Any server-side fetch must refuse loopback, link-local, and private network
destinations unless the deployment explicitly opts in with
``ONEONE_ALLOW_PRIVATE_WEBHOOKS``. This is the SSRF boundary for the service.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlparse


class UrlPolicyError(ValueError):
    """The URL is malformed or points at a disallowed network destination."""


def _private_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast


def is_private_host(hostname: str, *, resolve_dns: bool = True) -> bool:
    lowered = hostname.lower().rstrip(".")
    if lowered in {"localhost", "localhost.localdomain"} or lowered.endswith(".local"):
        return True
    if _private_address(lowered):
        return True
    if not resolve_dns:
        return False
    try:
        addresses = socket.getaddrinfo(hostname, None)
    except socket.gaierror:
        return False
    return any(_private_address(address[4][0]) for address in addresses)


def ensure_http_url(url: str, *, label: str = "URL") -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise UrlPolicyError(f"{label} must be an absolute http(s) URL")
    return url


_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.IGNORECASE)


def ensure_http_authority(url: str, *, label: str) -> None:
    """Validate an integration destination's authority without DNS or a client."""
    try:
        parsed = urlparse(url)
        authority = parsed.netloc
        host = parsed.hostname or ""
        port = parsed.port
        if (
            parsed.scheme not in {"http", "https"}
            or not host
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url)
            or parsed.username is not None
            or "\\" in authority
            or "%" in host
            or authority.endswith(":")
            or port == 0
        ):
            raise ValueError
        if authority.startswith("["):
            if not re.fullmatch(r"\[[^\]]+\](?::[0-9]+)?", authority):
                raise ValueError
            ipaddress.IPv6Address(host)
        else:
            hostname = host.removesuffix(".").encode("idna").decode("ascii")
            if len(hostname) > 253 or not all(
                _DNS_LABEL.fullmatch(part) for part in hostname.split(".")
            ):
                raise ValueError
    except ValueError:
        raise UrlPolicyError(f"{label} must be an absolute http(s) URL") from None


def ensure_allowed_url(
    url: str,
    *,
    allow_private: bool,
    label: str = "URL",
    resolve_dns: bool = True,
) -> str:
    try:
        ensure_http_url(url, label=label)
        parsed = urlparse(url)
        hostname = parsed.hostname or ""
        # Reading the parsed port rejects malformed or out-of-range values.
        _ = parsed.port
    except ValueError as exc:
        raise UrlPolicyError(f"{label} must be an absolute http(s) URL") from exc

    if not allow_private and is_private_host(hostname, resolve_dns=resolve_dns):
        raise UrlPolicyError(
            f"Private and loopback {label.lower()} destinations are disabled in this environment"
        )
    return url
