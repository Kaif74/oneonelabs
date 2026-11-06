"""Voice catalog backed by the voices the local Flite engine actually ships."""

from app.schemas import VoiceList, VoiceRead

VOICES: tuple[VoiceRead, ...] = (
    VoiceRead(
        id="slt",
        name="SLT",
        provider="Flite",
        language="English (US)",
        gender="female",
        description="Clear US English female voice included with Flite.",
    ),
    VoiceRead(
        id="kal",
        name="Kal",
        provider="Flite",
        language="English (US)",
        gender="male",
        description="Warm US English male voice included with Flite.",
    ),
    VoiceRead(
        id="kal16",
        name="Kal 16 kHz",
        provider="Flite",
        language="English (US)",
        gender="male",
        description="16 kHz US English male voice tuned for telephony audio.",
    ),
    VoiceRead(
        id="awb",
        name="AWB",
        provider="Flite",
        language="English (Scotland)",
        gender="male",
        description="Scottish English male voice included with Flite.",
    ),
    VoiceRead(
        id="rms",
        name="RMS",
        provider="Flite",
        language="English (US)",
        gender="male",
        description="Neutral US English male voice included with Flite.",
    ),
    VoiceRead(
        id="rp",
        name="RP",
        provider="Flite",
        language="English (UK)",
        gender="male",
        description="Received Pronunciation English male voice included with Flite.",
    ),
)


def voice_catalog() -> VoiceList:
    return VoiceList(items=list(VOICES), total=len(VOICES))


def voice_by_id(voice_id: str) -> VoiceRead | None:
    return next((voice for voice in VOICES if voice.id == voice_id), None)


def voice_exists(voice_id: str) -> bool:
    return voice_by_id(voice_id) is not None
