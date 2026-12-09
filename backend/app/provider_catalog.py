"""Curated provider catalog surfaced to the workspace connection editor.

The runtime only speaks the OpenAI-compatible ``POST {base}/chat/completions``
contract, so every LLM entry is an OpenAI-compatible base URL. Deepgram is the
only speech entry. The catalog is filtered to the hosts the deployment
administrator has enabled, with any unrecognized allowed host offered as a
generic OpenAI-compatible entry.
"""

from dataclasses import dataclass
from urllib.parse import urlsplit

from app.core.config import Settings


@dataclass(frozen=True)
class KnownProvider:
    id: str
    label: str
    kind: str
    endpoint: str
    host: str
    models: tuple[str, ...] = ()
    docs_url: str | None = None


def _known(
    id: str,
    label: str,
    endpoint: str,
    *,
    kind: str = "llm",
    models: tuple[str, ...] = (),
    docs_url: str | None = None,
) -> KnownProvider:
    return KnownProvider(
        id=id,
        label=label,
        kind=kind,
        endpoint=endpoint,
        host=urlsplit(endpoint).hostname or "",
        models=models,
        docs_url=docs_url,
    )


# Registry order is the order the deployment offers these providers. The host
# is derived from the endpoint so the allowlist check stays in one place.
KNOWN_PROVIDERS: tuple[KnownProvider, ...] = (
    _known("openai", "OpenAI", "https://api.openai.com/v1"),
    _known("anthropic", "Anthropic", "https://api.anthropic.com/v1"),
    _known(
        "gemini",
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai",
    ),
    _known("groq", "Groq", "https://api.groq.com/openai/v1"),
    _known("openrouter", "OpenRouter", "https://openrouter.ai/api/v1"),
    _known("deepseek", "DeepSeek", "https://api.deepseek.com/v1"),
    _known("mistral", "Mistral AI", "https://api.mistral.ai/v1"),
    _known("together", "Together AI", "https://api.together.xyz/v1"),
    _known("xai", "xAI", "https://api.x.ai/v1"),
    _known("cerebras", "Cerebras", "https://api.cerebras.ai/v1"),
    _known("fireworks", "Fireworks AI", "https://api.fireworks.ai/inference/v1"),
    _known("perplexity", "Perplexity", "https://api.perplexity.ai"),
    _known("sambanova", "SambaNova", "https://api.sambanova.ai/v1"),
    _known("novita", "Novita AI", "https://api.novita.ai/v3/openai"),
    _known("hyperbolic", "Hyperbolic", "https://api.hyperbolic.xyz/v1"),
    _known("moonshot", "Moonshot AI", "https://api.moonshot.cn/v1"),
    _known("cohere", "Cohere", "https://api.cohere.ai/compatibility/v1"),
    _known(
        "deepgram",
        "Deepgram",
        "https://api.deepgram.com",
        kind="speech",
        models=("nova-3",),
    ),
)


def _entry(provider: KnownProvider) -> dict[str, object]:
    return {
        "id": provider.id,
        "label": provider.label,
        "kind": provider.kind,
        "endpoint": provider.endpoint,
        "host": provider.host,
        "models": list(provider.models),
        "docs_url": provider.docs_url,
    }


def _generic_entry(host: str) -> dict[str, object]:
    return {
        "id": host.replace(".", "-"),
        "label": host,
        "kind": "llm",
        "endpoint": f"https://{host}",
        "host": host,
        "models": [],
        "docs_url": None,
    }


def catalog_for(settings: Settings) -> list[dict[str, object]]:
    """Return the provider entries the deployment offers, in a stable order."""
    allowed = set(settings.provider_allowed_hosts)
    allow_any = settings.provider_allow_any_host
    entries = [
        _entry(provider)
        for provider in KNOWN_PROVIDERS
        if allow_any or provider.host in allowed
    ]
    if not allow_any:
        known_hosts = {provider.host for provider in KNOWN_PROVIDERS}
        entries.extend(_generic_entry(host) for host in sorted(allowed - known_hosts))
    return entries
