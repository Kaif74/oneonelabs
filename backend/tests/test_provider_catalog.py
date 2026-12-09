from app.core.config import Settings
from app.provider_catalog import catalog_for


def test_catalog_filters_to_the_allowlist():
    settings = Settings(
        provider_allowed_hosts=["api.openai.com"], provider_allow_any_host=False
    )
    hosts = {entry["host"] for entry in catalog_for(settings)}
    assert hosts == {"api.openai.com"}


def test_unknown_allowed_host_becomes_a_generic_entry():
    settings = Settings(
        provider_allowed_hosts=["llm.example.com"], provider_allow_any_host=False
    )
    entries = catalog_for(settings)
    assert entries[0]["id"] == "llm-example-com"
    assert entries[0]["label"] == "llm.example.com"
    assert entries[0]["endpoint"] == "https://llm.example.com"
    assert entries[0]["kind"] == "llm"


def test_allow_any_host_offers_every_known_provider():
    settings = Settings(provider_allowed_hosts=[], provider_allow_any_host=True)
    ids = {entry["id"] for entry in catalog_for(settings)}
    assert {"openai", "groq", "deepgram"} <= ids
    assert next(e for e in catalog_for(settings) if e["id"] == "deepgram")["kind"] == "speech"


def test_catalog_endpoint_shape(client, monkeypatch):
    response = client.get("/api/v1/provider-connections/catalog")
    assert response.status_code == 200
    body = response.json()
    assert isinstance(body["providers"], list)
    assert isinstance(body["allow_custom"], bool)
