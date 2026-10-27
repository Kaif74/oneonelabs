from fastapi import APIRouter

router = APIRouter()


@router.get("/", tags=["meta"])
def root() -> dict[str, str]:
    return {
        "service": "OneOne Labs API",
        "version": "0.1.0",
        "docs": "/docs",
    }


@router.get("/healthz", tags=["meta"])
def healthz() -> dict[str, str]:
    return {"status": "ok"}
