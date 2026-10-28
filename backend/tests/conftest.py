from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.core.db import get_session
from app.main import create_app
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


@pytest.fixture()
def engine() -> Engine:
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(test_engine)
    with Session(test_engine) as session:
        seed_demo_data(session)
        seed_knowledge_data(session)
        seed_tools_data(session)
        seed_telephony_data(session)
        seed_tests_data(session)
        seed_channels_data(session)
        seed_campaigns_data(session)
        seed_analytics_data(session)
        seed_webhooks_data(session)
    return test_engine


@pytest.fixture()
def client(engine: Engine) -> Generator[TestClient, None, None]:
    app = create_app(init_storage=False, engine=engine)

    def override_session() -> Generator[Session, None, None]:
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
