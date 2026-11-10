import httpx

from app.provider_network import PublicProviderTransport


def test_transport_pins_tcp_destination_but_preserves_tls_name_and_host(monkeypatch):
    seen = []
    monkeypatch.setattr("app.provider_network.public_address", lambda host: "93.184.216.34")

    def handle(_transport, request):
        seen.append((request.url.host, request.headers["Host"], request.extensions["sni_hostname"]))
        return httpx.Response(200)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    with httpx.Client(transport=PublicProviderTransport(), trust_env=False) as client:
        assert client.get("https://api.openai.com/v1/models").status_code == 200
    assert seen == [("93.184.216.34", "api.openai.com", "api.openai.com")]
