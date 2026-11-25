from fastapi import APIRouter

from app.api.deps import WorkspaceSessionDep
from app.schemas import VoiceList
from app.voices import voice_catalog

router = APIRouter(tags=["voices"], prefix="/voices")


@router.get("", response_model=VoiceList)
def list_voices(session: WorkspaceSessionDep) -> VoiceList:
    return voice_catalog(session)