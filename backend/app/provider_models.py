"""Model catalogs for the provider endpoints supported by the agent runtime."""

import re

import httpx
from pydantic import BaseModel, Field

from app.provider_network import PublicProviderTransport

DEEPGRAM_ENDPOINT = "https://api.deepgram.com"
GROQ_ENDPOINT = "https://api.groq.com/openai/v1"
FLUX_STT_MODELS = frozenset({"flux-general-en", "flux-general-multi"})
NOVA_STT_LANGUAGES = {
    "nova-3": "multi",
    "nova-3-general": "multi",
    "nova-3-medical": "multi",
    "nova-3-pharma": "en",
    "nova-2": "multi",
    "nova-2-general": "multi",
    "nova-2-meeting": "en",
    "nova-2-phonecall": "en",
    "nova-2-finance": "en",
    "nova-2-conversationalai": "en",
    "nova-2-voicemail": "en",
    "nova-2-video": "en",
    "nova-2-medical": "en",
    "nova-2-drivethru": "en",
    "nova-2-automotive": "en",
    "nova-2-atc": "en",
}
DEEPGRAM_STT_MODELS = NOVA_STT_LANGUAGES.keys() | FLUX_STT_MODELS
DEEPGRAM_VOICE_PATTERN = r"^(?:aura|flux)-[a-z0-9]+(?:-[a-z0-9]+)+$"
# Deepgram's public /v1/models may omit Flux. Supplement it with documented
# examples and let users enter other voice IDs from the Flux voice catalog.
_FLUX_TTS_EXAMPLES = {
    "flux-hannah-en": "Flux Hannah (English)",
    "flux-kit-en": "Flux Kit (English)",
    "flux-anjali-hi": "Flux Anjali (Hindi)",
    "flux-arjun-hi": "Flux Arjun (Hindi)",
}
_GROQ_NON_CHAT = re.compile(
    r"(?:^|[/_-])(?:whisper|orpheus|canopylabs|tts|embed(?:ding)?|rerank)(?:$|[/_-])"
    r"|prompt-guard|safeguard|guardrail|moderation",
    re.IGNORECASE,
)


class ModelOption(BaseModel):
    id: str
    name: str


class ModelCatalog(BaseModel):
    llm: list[ModelOption] = Field(default_factory=list)
    stt: list[ModelOption] = Field(default_factory=list)
    tts: list[ModelOption] = Field(default_factory=list)


def _models(payload: dict, field: str):
    items = payload.get(field)
    if isinstance(items, list):
        yield from (item for item in items if isinstance(item, dict))


def _options(models: dict[str, str]) -> list[ModelOption]:
    return [ModelOption(id=model, name=models[model]) for model in sorted(models)]


def fetch_model_catalog(endpoint: str, key: str) -> ModelCatalog:
    speech = endpoint == DEEPGRAM_ENDPOINT
    path = "/v1/models" if speech else "/models"
    auth = "Token" if speech else "Bearer"
    with httpx.Client(
        timeout=10, follow_redirects=False, trust_env=False, transport=PublicProviderTransport()
    ) as client:
        response = client.get(endpoint + path, headers={"Authorization": f"{auth} {key}"})
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Invalid model catalog")
    if not speech:
        return ModelCatalog(
            llm=_options(
                {
                    model: model
                    for item in _models(payload, "data")
                    if isinstance((model := item.get("id")), str)
                    and 0 < len(model) <= 100
                    and item.get("active") is not False
                    and not _GROQ_NON_CHAT.search(model)
                }
            )
        )
    stt = {
        "flux-general-en": "Flux (English)",
        "flux-general-multi": "Flux (Multilingual)",
    }
    for item in _models(payload, "stt"):
        model = item.get("canonical_name")
        if (
            isinstance(model, str)
            and model in DEEPGRAM_STT_MODELS
            and item.get("streaming") is not False
        ):
            alias = model.removesuffix("-general")
            model = alias if alias in DEEPGRAM_STT_MODELS else model
            stt[model] = model
    tts = dict(_FLUX_TTS_EXAMPLES)
    for item in _models(payload, "tts"):
        model = item.get("canonical_name")
        if (
            isinstance(model, str)
            and len(model) <= 100
            and re.fullmatch(DEEPGRAM_VOICE_PATTERN, model)
            and item.get("streaming") is not False
        ):
            metadata = item.get("metadata")
            label = metadata.get("display_name") if isinstance(metadata, dict) else None
            tts[model] = label if isinstance(label, str) and label else model
    return ModelCatalog(stt=_options(stt), tts=_options(tts))
