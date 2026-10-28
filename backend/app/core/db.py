from collections.abc import Generator
from functools import lru_cache

from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine, select

from app.core.config import get_settings


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    connect_args = (
        {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
    )
    return create_engine(settings.database_url, connect_args=connect_args, pool_pre_ping=True)


def get_session() -> Generator[Session, None, None]:
    with Session(get_engine()) as session:
        yield session


def init_db() -> None:
    SQLModel.metadata.create_all(get_engine())

    if not get_settings().seed_demo_data:
        return

    from app.models import Agent
    from app.seed import (
        seed_analytics_data,
        seed_campaigns_data,
        seed_channels_data,
        seed_demo_data,
        seed_knowledge_data,
        seed_telephony_data,
        seed_tests_data,
        seed_tools_data,
        seed_webhooks_data,
    )

    with Session(get_engine()) as session:
        if session.exec(select(Agent)).first() is None:
            seed_demo_data(session)
        seed_knowledge_data(session)
        seed_tools_data(session)
        seed_telephony_data(session)
        seed_tests_data(session)
        seed_channels_data(session)
        seed_campaigns_data(session)
        seed_analytics_data(session)
        seed_webhooks_data(session)
