"""Curated provider catalog surfaced to the workspace connection editor.

The runtime only speaks the OpenAI-compatible ``POST {base}/chat/completions``
contract, so every LLM entry is an OpenAI-compatible base URL. Deepgram is the
recognition connection; ElevenLabs is an optional preview synthesizer. The
catalog is filtered to the hosts the deployment
administrator has enabled, with any unrecognized allowed host offered as a
generic OpenAI-compatible entry.
"""

from dataclasses import dataclass
from urllib.parse import urlsplit

from app.core.config import Settings
from app.elevenlabs_tts import ELEVENLABS_ENDPOINT, ELEVENLABS_MODEL


@dataclass(frozen=True)
class KnownProvider:
    id: str
    label: str
    kind: str
    endpoint: str
    host: str
    models: tuple[str, ...] = ()
    docs_url: str | None = None
    verification_default_model: str | None = None


def _known(
    id: str,
    label: str,
    endpoint: str,
    *,
    kind: str = "llm",
    models: tuple[str, ...] = (),
    docs_url: str | None = None,
    verification_default_model: str | None = None,
) -> KnownProvider:
    return KnownProvider(
        id=id,
        label=label,
        kind=kind,
        endpoint=endpoint,
        host=urlsplit(endpoint).hostname or "",
        models=models,
        docs_url=docs_url,
        verification_default_model=verification_default_model,
    )


# Registry order is the order the deployment offers these providers. The host
# is derived from the endpoint so the allowlist check stays in one place.
KNOWN_PROVIDERS: tuple[KnownProvider, ...] = (
    _known("openai", "OpenAI", "https://api.openai.com/v1", models=("gpt-4o", "gpt-4o-mini")),
    _known("anthropic", "Anthropic", "https://api.anthropic.com/v1"),
    _known(
        "gemini",
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai",
    ),
    _known(
        "groq",
        "Groq",
        "https://api.groq.com/openai/v1",
        models=("openai/gpt-oss-20b", "openai/gpt-oss-120b"),
        verification_default_model="openai/gpt-oss-20b",
    ),
    _known(
        "openrouter",
        "OpenRouter",
        "https://openrouter.ai/api/v1",
        models=("openai/gpt-4o-mini",),
    ),
    # Current DeepSeek models default to thinking mode, whose tool calls require
    # reasoning content to be returned on follow-up requests.
    _known("deepseek", "DeepSeek", "https://api.deepseek.com/v1"),
    _known(
        "mistral",
        "Mistral AI",
        "https://api.mistral.ai/v1",
        models=("mistral-large-latest",),
    ),
    _known("together", "Together AI", "https://api.together.xyz/v1"),
    _known("xai", "xAI", "https://api.x.ai/v1", models=("grok-4.7",)),
    _known("cerebras", "Cerebras", "https://api.cerebras.ai/v1"),
    _known("fireworks", "Fireworks AI", "https://api.fireworks.ai/inference/v1"),
    _known("perplexity", "Perplexity", "https://api.perplexity.ai/orchestrator/v1"),
    _known("sambanova", "SambaNova", "https://api.sambanova.ai/v1"),
    _known("novita", "Novita AI", "https://api.novita.ai/v3/openai"),
    _known("hyperbolic", "Hyperbolic", "https://api.hyperbolic.xyz/v1"),
    _known("moonshot", "Moonshot AI", "https://api.moonshot.cn/v1"),
    _known("cohere", "Cohere", "https://api.cohere.com/compatibility/v1"),
    _known(
        "deepgram",
        "Deepgram",
        "https://api.deepgram.com",
        kind="speech",
        models=("nova-3",),
    ),
    _known(
        "elevenlabs",
        "ElevenLabs",
        ELEVENLABS_ENDPOINT,
        kind="tts",
        models=(ELEVENLABS_MODEL,),
        docs_url="https://elevenlabs.io/docs/api-reference/text-to-speech/stream",
        verification_default_model=ELEVENLABS_MODEL,
    ),
)


def _entry(provider: KnownProvider) -> dict[str, object]:
    return {
        "id": provider.id,
        "label": provider.label,
        "kind": provider.kind,
        "endpoint": provider.endpoint,
        "models": list(provider.models),
        "docs_url": provider.docs_url,
        "known": True,
        "verify_and_connect": provider.verification_default_model is not None,
        "default_model": provider.verification_default_model,
    }


def _generic_entry(host: str) -> dict[str, object]:
    return {
        "id": host,
        "label": host,
        "kind": "llm",
        "endpoint": f"https://{host}",
        "models": [],
        "docs_url": None,
        "known": False,
        "verify_and_connect": False,
        "default_model": None,
    }


def verification_preset(provider_id: str) -> KnownProvider | None:
    return next(
        (
            provider
            for provider in KNOWN_PROVIDERS
            if provider.id == provider_id and provider.verification_default_model is not None
        ),
        None,
    )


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
