import pytest

from app.core.config import Settings
from app.provider_catalog import catalog_for
from app.provider_connections import validate_endpoint


def test_catalog_filters_to_the_allowlist():
    settings = Settings(
        provider_allowed_hosts=["api.openai.com"], provider_allow_any_host=False
    )
    entries = catalog_for(settings)
    assert [entry["id"] for entry in entries] == ["openai"]
    assert entries[0]["known"] is True


def test_unknown_allowed_host_becomes_a_generic_entry():
    settings = Settings(
        provider_allowed_hosts=["llm.example.com"], provider_allow_any_host=False
    )
    entries = catalog_for(settings)
    assert entries[0]["id"] == "llm.example.com"
    assert entries[0]["label"] == "llm.example.com"
    assert entries[0]["endpoint"] == "https://llm.example.com"
    assert entries[0]["kind"] == "llm"
    assert entries[0]["known"] is False


def test_generic_entries_have_unique_ids():
    settings = Settings(
        provider_allowed_hosts=["a-b.com", "a.b.com"], provider_allow_any_host=False
    )
    ids = [entry["id"] for entry in catalog_for(settings)]
    assert len(ids) == len(set(ids)) == 2


@pytest.mark.parametrize(
    ("provider_id", "host", "endpoint"),
    [
        ("cohere", "api.cohere.com", "https://api.cohere.com/compatibility/v1"),
        ("perplexity", "api.perplexity.ai", "https://api.perplexity.ai/orchestrator/v1"),
    ],
)
def test_catalog_entries_use_the_openai_compatible_base_url(provider_id, host, endpoint):
    settings = Settings(
        provider_allowed_hosts=[host], provider_allow_any_host=False
    )
    entries = catalog_for(settings)
    assert [entry["id"] for entry in entries] == [provider_id]
    assert entries[0]["endpoint"] == endpoint


def test_allowlist_matching_is_case_insensitive_when_saving_a_catalog_provider(client, monkeypatch):
    settings = Settings(
        provider_allowed_hosts=["API.OpenAI.com"], provider_allow_any_host=False
    )
    monkeypatch.setattr("app.provider_connections.get_settings", lambda: settings)
    monkeypatch.setattr("app.provider_connections.public_address", lambda _host: "93.184.216.34")
    response = client.get("/api/v1/provider-connections/catalog")
    assert response.status_code == 200
    [provider] = response.json()["providers"]
    assert provider["id"] == "openai"

    created = client.post(
        "/api/v1/provider-connections",
        json={
            "name": provider["label"],
            "kind": provider["kind"],
            "endpoint": provider["endpoint"],
            "model": provider["models"][0],
            "api_key": "test-provider-key",
        },
    )
    assert created.status_code == 201, created.text


def test_allow_any_host_offers_every_known_provider():
    settings = Settings(provider_allowed_hosts=[], provider_allow_any_host=True)
    ids = {entry["id"] for entry in catalog_for(settings)}
    assert {"openai", "groq", "deepgram"} <= ids
    assert next(e for e in catalog_for(settings) if e["id"] == "deepgram")["kind"] == "speech"


def test_catalog_keeps_presets_while_removing_retired_model_suggestions():
    settings = Settings(
        provider_allowed_hosts=[
            "api.anthropic.com",
            "generativelanguage.googleapis.com",
            "api.deepseek.com",
            "api.x.ai",
        ],
        provider_allow_any_host=False,
    )
    entries = {entry["id"]: entry["models"] for entry in catalog_for(settings)}
    assert entries == {
        "anthropic": [],
        "gemini": [],
        "deepseek": [],
        "xai": ["grok-4.7"],
    }


def test_catalog_endpoint_shape(client, monkeypatch):
    response = client.get("/api/v1/provider-connections/catalog")
    assert response.status_code == 200
    body = response.json()
    assert isinstance(body["providers"], list)
    assert isinstance(body["allow_custom"], bool)
    for provider in body["providers"]:
        assert set(provider) == {
            "id",
            "label",
            "kind",
            "endpoint",
            "models",
            "docs_url",
            "known",
            "verify_and_connect",
            "default_model",
        }
        assert provider["known"] is True


def test_allow_any_host_accepts_a_non_allowlisted_public_host(monkeypatch):
    monkeypatch.setattr(
        "app.provider_connections.get_settings",
        lambda: Settings(provider_allowed_hosts=["api.openai.com"], provider_allow_any_host=True),
    )
    monkeypatch.setattr("app.provider_connections.public_address", lambda _host: "93.184.216.34")
    assert validate_endpoint("https://llm.corp.example/v1", "llm") == "https://llm.corp.example/v1"


def test_allow_any_host_still_rejects_a_private_address(monkeypatch):
    monkeypatch.setattr(
        "app.provider_connections.get_settings",
        lambda: Settings(provider_allowed_hosts=[], provider_allow_any_host=True),
    )

    def private(_host):
        raise ValueError("Provider endpoints must resolve exclusively to public addresses")

    monkeypatch.setattr("app.provider_connections.public_address", private)
    with pytest.raises(ValueError, match="public addresses"):
        validate_endpoint("https://internal.example/v1", "llm")


def test_non_allowlisted_host_is_rejected_when_any_host_is_disabled(monkeypatch):
    monkeypatch.setattr(
        "app.provider_connections.get_settings",
        lambda: Settings(provider_allowed_hosts=["api.openai.com"], provider_allow_any_host=False),
    )
    monkeypatch.setattr("app.provider_connections.public_address", lambda _host: "93.184.216.34")
    with pytest.raises(ValueError, match="enabled by the deployment administrator"):
        validate_endpoint("https://llm.corp.example/v1", "llm")
