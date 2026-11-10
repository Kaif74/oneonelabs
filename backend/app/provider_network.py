"""Public-address DNS pinning with normal TLS hostname verification."""

import ipaddress
import socket

import httpx


def public_address(hostname: str) -> str:
    try:
        records = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("Provider hostname could not be resolved") from exc
    addresses = [record[4][0] for record in records]
    if not addresses or any(not ipaddress.ip_address(value).is_global for value in addresses):
        raise ValueError("Provider endpoints must resolve exclusively to public addresses")
    return addresses[0]


class PublicProviderTransport(httpx.HTTPTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        hostname = request.url.host
        address = public_address(hostname)
        request.headers["Host"] = request.url.netloc.decode("ascii")
        request.extensions["sni_hostname"] = hostname
        request.url = request.url.copy_with(host=address)
        return super().handle_request(request)
