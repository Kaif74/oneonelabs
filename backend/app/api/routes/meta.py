from fastapi import APIRouter

router = APIRouter()


@router.get("/", tags=["meta"])
def root() -> dict[str, str]:
    return {
        "service": "OneOne Labs API",
        "version": "1.0.0",
        "docs": "/docs",
    }
