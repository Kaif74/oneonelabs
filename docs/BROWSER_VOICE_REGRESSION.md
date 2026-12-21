# Authenticated Browser Voice regression

From this repository's root, run:

```sh
cd backend
uv run pytest -q tests/test_browser_voice_conversation.py
```

Use the same dependencies as the backend test suite. The test signs in to
FastAPI's in-process test app, creates a preview session and an audio ticket,
and exercises the actual authenticated Browser Voice WebSocket and runtime.
A synthetic 16 kHz microphone frame drives fake Nova 3 recognition, the actual
streaming model client receives mocked HTTP responses, and fake Aura sends tagged
48 kHz PCM frames. No provider credentials, network, or carrier is involved.

It verifies the greeting drains, the first caller question receives a reply,
a stable interim from the second question interrupts that reply and drops
in-flight old PCM, the second question gets its own completed PCM reply, and
normal End closes with code 1000 without a failure or extra audio. It checks
that both turns are persisted. At the WebSocket boundary, PCM proves delivery,
not what a browser rendered or a listener heard.

For optional offline worklet verification, use Node 22+ on PATH and run from
the repository root:

```sh
cd backend
ONEONE_VOICE_REGRESSION_RENDER=1 uv run pytest -q tests/test_browser_voice_conversation.py
```

When enabled, the test replays the exact synthetic frames received from the
WebSocket into the shipped playback worklet with a virtual clock. It checks
that greeting and second-turn samples render completely, the first reply's
queued tail stops, no old waveform leaks into the next reply, and output is
silent at End. No traces or audio files are written.

These are **synthetic transport and offline rendering** checks, not a live
device, speech recognizer, React Preview screen, worker-relay path, or acoustic
latency and voice-quality test. The separate
[Chromium loopback](BROWSER_AUDIO_LOOPBACK.md) exercises actual browser audio
graphs with a mock server, and the
[transport comparison](BROWSER_TRANSPORT_COMPARISON.md) is a separate test.
