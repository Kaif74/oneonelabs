"""Whether an agent draft can start a voice preview, with distinct reasons.

The runtime resolves providers in several places, so a missing prerequisite used
to surface late as a generic "Assigned speech connection is unavailable" - even
when the real gap was the LLM. This module applies the same resolution rules the
runtime uses and reports the first blocking reason with an actionable message,
so the preview can explain the problem before requesting the microphone.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlmodel import Session

from app.audio import audio_available
from app.core.config import Settings, get_settings
from app.model_labels import preview_model_label
from app.models import ProviderConnection
from app.provider_connections import runtime_connection
from app.security import decrypt_secret

AUDIO_DISABLED = "audio_disabled"
LLM_MISSING = "llm_missing"
LLM_UNAVAILABLE = "llm_unavailable"
LLM_UNCONFIGURED = "llm_unconfigured"
SPEECH_MISSING = "speech_missing"
SPEECH_UNAVAILABLE = "speech_unavailable"

_ASSIGNMENT_HINT = "Assign providers in Settings > AI connections."


@dataclass(frozen=True)
class VoiceReadiness:
    """The first blocking reason for a voice preview, if any."""

    ready: bool
    code: str | None
    detail: str | None
    llm_connection_id: str | None
    speech_connection_id: str | None
    local_fallback: bool
    llm_model: str | None = None


def _resolve(session: Session, agent_id: str, kind: str):
    """Return ``(connection, error)``; ``error`` marks an unusable assignment."""

    try:
        return runtime_connection(session, agent_id, kind), None
    except (RuntimeError, ValueError) as exc:
        return None, str(exc) or "unavailable"


def _bound_model_label(connection: ProviderConnection | None) -> str | None:
    if connection is None:
        return None
    # A custom provider credential pasted into the adjacent model field can
    # look like a valid model ID. Check locally and fail closed for the display
    # only; this must not add a health request or change readiness gating.
    try:
        api_key = decrypt_secret(connection.credentials_encrypted)
    except RuntimeError:
        return None
    return preview_model_label(connection.model, api_key=api_key) if api_key else None


def preview_readiness(
    session: Session,
    agent_id: str,
    *,
    settings: Settings | None = None,
) -> VoiceReadiness:
    """Report whether the agent can start a voice preview and why not."""

    settings = settings or get_settings()
    local_fallback = bool(settings.allow_local_audio and audio_available(settings))

    llm, llm_error = _resolve(session, agent_id, "llm")
    speech, speech_error = _resolve(session, agent_id, "speech")

    llm_connection_id = llm.id if llm is not None else None
    speech_connection_id = speech.id if speech is not None else None
    # Readiness describes configuration, not a successful model request.
    bound_model = _bound_model_label(llm)
    installation_model = (
        preview_model_label(settings.llm_model, api_key=settings.llm_api_key)
        if settings.allow_installation_llm and settings.llm_configured
        else None
    )
    # A bound failure must not be presented as an installation fallback.
    effective_model = bound_model if llm is not None else installation_model
    if llm_error:
        effective_model = None

    if not settings.audio_enabled:
        return VoiceReadiness(
            False,
            AUDIO_DISABLED,
            "Audio is disabled by the administrator",
            llm_connection_id,
            speech_connection_id,
            False,
            effective_model,
        )

    if llm_error:
        return VoiceReadiness(
            False,
            LLM_UNAVAILABLE,
            f"The LLM connection assigned to this agent is unavailable. {_ASSIGNMENT_HINT}",
            llm_connection_id,
            speech_connection_id,
            local_fallback,
            bound_model,
        )
    if llm is None:
        if settings.allow_installation_llm and not settings.llm_configured:
            return VoiceReadiness(
                False,
                LLM_UNCONFIGURED,
                "No LLM provider is configured. Ask the deployment administrator to set "
                "the installation LLM settings, or assign a connection to this agent.",
                None,
                speech_connection_id,
                local_fallback,
                None,
            )
        if not settings.allow_installation_llm:
            return VoiceReadiness(
                False,
                LLM_MISSING,
                "Assign an LLM connection to this agent before starting a voice preview. "
                f"{_ASSIGNMENT_HINT}",
                None,
                speech_connection_id,
                local_fallback,
                None,
            )

    if speech_error:
        return VoiceReadiness(
            False,
            SPEECH_UNAVAILABLE,
            f"The speech connection assigned to this agent is unavailable. {_ASSIGNMENT_HINT}",
            llm_connection_id,
            speech_connection_id,
            False,
            effective_model,
        )
    if speech is None and not local_fallback:
        return VoiceReadiness(
            False,
            SPEECH_MISSING,
            "Assign a Deepgram speech connection to this agent in Settings > AI "
            "connections. Local audio requires explicit deployment opt-in.",
            llm_connection_id,
            None,
            False,
            effective_model,
        )

    return VoiceReadiness(
        True,
        None,
        None,
        llm_connection_id,
        speech_connection_id,
        local_fallback,
        effective_model,
    )


__all__ = [
    "AUDIO_DISABLED",
    "LLM_MISSING",
    "LLM_UNAVAILABLE",
    "LLM_UNCONFIGURED",
    "SPEECH_MISSING",
    "SPEECH_UNAVAILABLE",
    "VoiceReadiness",
    "preview_readiness",
]
