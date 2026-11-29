"""Voice catalog backed by the workspace's Deepgram account.

The catalog is fetched live from Deepgram's ``GET /v1/models`` endpoint using the
workspace's own Deepgram speech connection, so the agent voice picker only ever
offers real, currently-available voices. Nothing is hard-coded or billed: the
models endpoint is a read-only metadata call.

When no Deepgram connection is configured the catalog is empty. Agent updates
still accept plausible Deepgram voice ids (so configuration can be prepared), but
they are always real Deepgram model names, never local placeholder voices.
"""

from __future__ import annotations

import logging
import re
import threading
import time

import httpx
from sqlmodel import Session, select

from app.models import ProviderConnection
from app.provider_models import DEEPGRAM_VOICE_PATTERN
from app.provider_network import PublicProviderTransport
from app.schemas import VoiceList, VoiceRead
from app.security import decrypt_secret

logger = logging.getLogger("oneone.voices")

_DEEPGRAM_VOICE = re.compile(DEEPGRAM_VOICE_PATTERN)
_CACHE_TTL_SECONDS = 300.0
_cache: dict[str, tuple[float, tuple[VoiceRead, ...]]] = {}
_cache_lock = threading.Lock()

_LANGUAGES = {
    "en": "English",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "ja": "Japanese",
    "nl": "Dutch",
    "hi": "Hindi",
    "pt": "Portuguese",
    "ko": "Korean",
    "zh": "Chinese",
}


def _language(model: dict) -> str:
    metadata = model.get("metadata") or {}
    accent = str(metadata.get("accent") or "").strip()
    languages = model.get("languages") or []
    code = ""
    if isinstance(languages, list):
        values = [str(item) for item in languages if isinstance(item, str)]
        code = next((item for item in values if "-" in item), values[0] if values else "")
    base = code.split("-")[0].lower() if code else ""
    label = _LANGUAGES.get(base, base.title() or "Unknown")
    if accent and accent.lower() not in label.lower():
        return f"{label} ({accent})"
    return label


def _gender(tags: list[str]) -> str:
    lowered = {tag.lower() for tag in tags}
    if "feminine" in lowered:
        return "female"
    if "masculine" in lowered:
        return "male"
    return "neutral"


def _voice_from_model(canonical: str, model: dict) -> VoiceRead:
    metadata = model.get("metadata") or {}
    tags = [str(tag) for tag in (metadata.get("tags") or [])]
    raw_name = str(metadata.get("display_name") or model.get("name") or canonical)
    name = raw_name.replace("_", " ").strip()
    if name:
        name = name[0].upper() + name[1:]
    description_parts = [tag for tag in tags if tag.lower() not in {"feminine", "masculine"}]
    architecture = str(model.get("architecture") or "Deepgram")
    description = ", ".join(description_parts) or architecture
    return VoiceRead(
        id=canonical,
        name=name or canonical,
        provider="Deepgram",
        language=_language(model),
        gender=_gender(tags),
        description=description,
    )


def fetch_deepgram_voices(endpoint: str, api_key: str) -> tuple[VoiceRead, ...]:
    """Read the TTS models for one Deepgram account. Read-only and bounded."""

    url = endpoint.rstrip("/") + "/v1/models"
    try:
        with httpx.Client(
            timeout=10,
            follow_redirects=False,
            trust_env=False,
            transport=PublicProviderTransport(),
        ) as client:
            response = client.get(url, headers={"Authorization": f"Token {api_key}"})
            if not response.is_success:
                logger.info("Deepgram models request failed status=%s", response.status_code)
                return ()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("Deepgram models request failed error=%s", type(exc).__name__)
        return ()
    models = payload.get("tts") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        return ()
    voices: list[VoiceRead] = []
    for model in models:
        if not isinstance(model, dict):
            continue
        canonical = str(model.get("canonical_name") or model.get("name") or "").strip()
        if not canonical:
            continue
        voices.append(_voice_from_model(canonical, model))
    voices.sort(
        key=lambda voice: (
            0 if voice.language.startswith("English") else 1,
            voice.name.lower(),
        )
    )
    return tuple(voices)


def _speech_connection(session: Session) -> ProviderConnection | None:
    record = session.exec(
        select(ProviderConnection).where(
            ProviderConnection.kind == "speech",
            ProviderConnection.status != "revoked",
            ProviderConnection.credentials_encrypted != "",
        )
    ).first()
    return record


def voice_catalog(session: Session) -> VoiceList:
    record = _speech_connection(session)
    if record is None:
        return VoiceList(items=[], total=0)
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(record.id)
        if cached is not None and now - cached[0] < _CACHE_TTL_SECONDS:
            voices = cached[1]
            return VoiceList(items=list(voices), total=len(voices))
    try:
        api_key = decrypt_secret(record.credentials_encrypted)
    except RuntimeError:
        return VoiceList(items=[], total=0)
    voices = fetch_deepgram_voices(record.endpoint, api_key)
    with _cache_lock:
        _cache[record.id] = (now, voices)
    return VoiceList(items=list(voices), total=len(voices))


def is_deepgram_voice(voice_id: str) -> bool:
    return bool(_DEEPGRAM_VOICE.fullmatch(voice_id.strip()))


def voice_name_from_id(voice_id: str) -> str:
    """Derive a readable name from a Deepgram model id (offline fallback)."""

    parts = voice_id.split("-")
    if parts and parts[0] == "aura":
        if len(parts) > 2 and parts[1].isdigit():
            name = parts[2]
        else:
            name = parts[1] if len(parts) > 1 else ""
    elif parts and parts[0] == "flux" and len(parts) > 1:
        name = parts[1]
    else:
        name = voice_id
    return name.replace("_", " ").title() or voice_id


def voice_by_id(session: Session, voice_id: str) -> VoiceRead | None:
    catalog = voice_catalog(session)
    return next((voice for voice in catalog.items if voice.id == voice_id), None)


def voice_exists(session: Session, voice_id: str) -> bool:
    catalog = voice_catalog(session)
    if catalog.total:
        return any(voice.id == voice_id for voice in catalog.items)
    return is_deepgram_voice(voice_id)


def clear_voice_cache() -> None:
    with _cache_lock:
        _cache.clear()
