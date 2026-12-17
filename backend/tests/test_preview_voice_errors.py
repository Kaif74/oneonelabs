"""Failure frames on the local browser audio path must not include raw exceptions."""

import asyncio

import pytest


@pytest.mark.parametrize(
    ("stage", "function", "detail"),
    [
        ("stt_failed", "transcribe_pcm", "Speech recognition failed"),
        ("turn_failed", "run_runtime_turn", "Agent turn failed"),
        ("tts_failed", "synthesize_pcm", "Speech synthesis failed"),
    ],
)
def test_local_preview_error_is_typed_and_bounded(monkeypatch, stage, function, detail):
    pipeline = pytest.importorskip("app.audio_pipeline", exc_type=ImportError)

    def fail(*_args):
        raise RuntimeError("PRIVATE_FIXTURE_DETAIL")

    monkeypatch.setattr(pipeline, function, fail)

    async def run():
        error = asyncio.get_running_loop().create_future()

        async def emit(event):
            if event["type"] == "error" and not error.done():
                error.set_result(event)

        async def send_audio(_data):
            pytest.fail("Failed pipeline must not send audio")

        preview = pipeline.LocalAudioPipeline(
            engine=None, session_id="fixture", emit=emit, send_audio=send_audio
        )
        try:
            await preview.start()
            if stage == "tts_failed":
                await preview.say("Fictional greeting")
            elif stage == "turn_failed":
                await preview.push_text("Fictional request")
            else:
                # 384ms voiced, then 960ms silence satisfies the local VAD.
                for frame in [b"\x00\x20" * 512] * 12 + [b"\x00\x00" * 512] * 30:
                    await preview.push_audio(frame)
            assert await asyncio.wait_for(error, 5) == {
                "type": "error", "code": stage, "detail": detail
            }
        finally:
            await preview.stop()

    asyncio.run(run())
