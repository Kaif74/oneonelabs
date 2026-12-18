"""Round-trip the nullable Twilio reporting columns on SQLite."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from app.core.config import get_settings


def test_twilio_voice_startup_round_trip(tmp_path, monkeypatch):
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "migrations"))
    db_url = f"sqlite:///{tmp_path / 'twilio-startup.db'}"
    monkeypatch.setenv("ONEONE_DATABASE_URL", db_url)
    monkeypatch.setenv("ONEONE_AUTO_CREATE_TABLES", "false")
    get_settings.cache_clear()
    engine = create_engine(db_url)
    columns = {"carrier_answered_at", "carrier_unanswered_at", "voice_agent_ready_at"}

    def inspect_call_columns():
        return {column["name"]: column for column in inspect(engine).get_columns("calls")}

    try:
        command.upgrade(config, "f2d5b7e9a1c3")
        before = inspect_call_columns()
        assert not (columns & before.keys())
        command.upgrade(config, "head")
        observed = inspect_call_columns()
        assert columns <= observed.keys()
        assert all(observed[name]["nullable"] for name in columns)
        command.downgrade(config, "f2d5b7e9a1c3")
        assert inspect_call_columns().keys() == before.keys()
    finally:
        engine.dispose()
        get_settings.cache_clear()
