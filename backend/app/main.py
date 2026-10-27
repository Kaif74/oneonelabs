from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.engine import Engine

from app.api.router import api_router, meta_router
from app.core.config import get_settings
from app.core.db import get_engine, init_db


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


def create_app(*, init_storage: bool = True, engine: Engine | None = None) -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description=(
            "Agents, conversations, knowledge, tools, and the text runtime that will "
            "power OneOne Labs voice experiences. The Pipecat audio transport lands in "
            "the next module."
        ),
        lifespan=lifespan if init_storage else None,
    )
    app.state.engine = engine or get_engine()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(meta_router)
    app.include_router(api_router, prefix=settings.api_prefix)
    return app


app = create_app()
