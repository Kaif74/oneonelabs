"""Deterministic providers for the isolated multi-process voice smoke test.

Mounted into disposable containers by scripts/smoke_voice_workers.py. This module
refuses any database except oneone_test under its restricted application role.
"""

import asyncio
import json
import sys
import time

from loguru import logger
from sqlalchemy import text

from app import deepgram_audio, provider_connections, runtime
from app.core.db import get_engine
from app.main import create_app
from app.voice_worker import create_voice_worker_app
from app.voice_worker import main as run_worker

engine = get_engine()
with engine.connect() as connection:
    assert connection.scalar(text("SELECT current_database()")) == "oneone_test"
    assert connection.scalar(text("SELECT current_user")) == "oneone_app"

logger.remove()
logger.add(sys.stderr, level="INFO")
provider_connections.public_address = lambda _: "93.184.216.34"
deepgram_audio.public_address = lambda _: "93.184.216.34"


def completion(payload, settings, on_delta=None):
    messages = payload["messages"]
    user = next(item["content"] for item in reversed(messages) if item["role"] == "user")
    if "hang" in user.lower():
        time.sleep(30)
    elif "slow" in user.lower():
        time.sleep(2)
    if "lookup" in user.lower() and messages[-1]["role"] != "tool":
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "fixture-call",
                    "type": "function",
                    "function": {"name": "fixture_lookup", "arguments": "{}"},
                }
            ],
        }
    content = "The pool closes at 10 PM [1]."
    if on_delta:
        on_delta("The pool closes ")
        on_delta("at 10 PM [1].")
    return {"content": content}


runtime._post_completion = completion


class SpeechSocket:
    def __init__(self, uri, **kwargs):
        self.events = asyncio.Queue()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.events.get()

    async def send(self, data):
        if isinstance(data, bytes):
            await self.events.put(
                json.dumps(
                    {
                        "type": "Results",
                        "is_final": True,
                        "speech_final": True,
                        "channel": {"alternatives": [{"transcript": "lookup pool hours"}]},
                    }
                )
            )
            return
        command = json.loads(data)
        if command["type"] == "Speak":
            await self.events.put(json.dumps({"type": "SpeechStarted"}))
            await self.events.put(b"\0\1" * 160)
        elif command["type"] == "Flush":
            await self.events.put(json.dumps({"type": "SpeechMetadata"}))
        elif command["type"] == "Interrupt":
            await self.events.put(json.dumps({"type": "SpeechInterrupted"}))


deepgram_audio.connect = SpeechSocket

api = create_app(init_storage=False, engine=engine)


@api.post("/fixture/tool")
def fixture_tool():
    return {"available": True}


worker = create_voice_worker_app(engine)


if __name__ == "__main__":
    # Use the production drain-aware process entry point with the fixture adapters.
    import app.voice_worker as voice_worker

    voice_worker.app = worker
    run_worker()
