"""Public-address DNS pinning with normal TLS hostname verification."""

import asyncio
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
        _pin_request(request, public_address(request.url.host))
        return super().handle_request(request)


class AsyncPublicProviderTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        _pin_request(request, await asyncio.to_thread(public_address, request.url.host))
        return await super().handle_async_request(request)


def _pin_request(request: httpx.Request, address: str) -> None:
    request.headers["Host"] = request.url.netloc.decode("ascii")
    request.extensions["sni_hostname"] = request.url.host
    request.url = request.url.copy_with(host=address)
