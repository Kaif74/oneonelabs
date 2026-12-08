"""Replay a single-utterance WAV through the deployed audio endpoint.

With ``--replay`` this also drives the offline, deterministic playback harness
``scripts/replay_voice.mjs`` (Track A), which loads the real
``public/voice-playback.js`` in a Node AudioWorkletProcessor shim. Those results
are SIMULATED/OFFLINE, not live-browser evidence.
"""

import argparse
import asyncio
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import wave
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from websockets.asyncio.client import connect

FRAME_BYTES = 640  # 20 ms, 16 kHz, mono PCM16
SILENCE = bytes(FRAME_BYTES)


def audible(frame):
    samples = struct.iter_unpack("<h", frame)
    return sum(sample * sample for (sample,) in samples) > (len(frame) // 2) * 100**2


def read_frames(path):
    with wave.open(str(path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (
            16000,
            1,
            2,
        ):
            raise ValueError("Provide a mono 16 kHz PCM16 WAV")
        if wav.getnframes() > 16000 * 30:
            raise ValueError("Use one utterance of at most 30 seconds")
        frames = []
        while frame := wav.readframes(FRAME_BYTES // 2):
            frames.append(frame.ljust(FRAME_BYTES, b"\0"))
    while frames and not audible(frames[-1]):
        frames.pop()
    if not frames:
        raise ValueError("The recording has no audible speech")
    return frames


async def acknowledge_playback(ws, playback_id, audio_bytes):
    """Report completed PCM consumption by the headless client."""
    if playback_id:
        await ws.send(json.dumps({
            "type": "playback",
            "playback_id": playback_id,
            "status": "finished",
            "played_ms": round(audio_bytes / (16000 * 2) * 1000),
        }))


async def measure_turn(ws, frames, *, turn_index: int | None = None):
    """Measure one ordinary turn and return correlated stage timings.

    Timestamps are monotonic milliseconds relative to the end of caller speech.
    ``turn_id`` comes from the final transcript and ``playback_id`` from the
    first audible reply chunk, so the caller turn, LLM reply and TTS playback can
    be joined across server, carrier and browser logs.
    """

    clock = asyncio.get_running_loop().time
    speech_start = None
    speech_end = None
    first_frame_at = None
    audio_bytes = 0
    playback_id = None
    turn_id = None
    generation = None

    async def send_pcm():
        nonlocal speech_start, speech_end, first_frame_at
        deadline = clock()
        index = 0
        while True:
            deadline += 0.020
            await asyncio.sleep(max(0, deadline - clock()))
            if index == 0:
                first_frame_at = clock()
            if index == len(frames) - 1:
                speech_end = clock()
            await ws.send(frames[index] if index < len(frames) else SILENCE)
            if index == 0:
                speech_start = clock()
            index += 1

    timings = {}
    transcript = False
    sender = asyncio.create_task(send_pcm())
    try:
        async with asyncio.timeout(60):
            while True:
                raw = await ws.recv()
                received = clock()
                if sender.done():
                    sender.result()
                if isinstance(raw, bytes):
                    audio_bytes += len(raw)
                    if "first_audio" in timings or not audible(raw):
                        continue
                    stage = "first_audio"
                else:
                    payload = json.loads(raw)
                    kind = payload["type"]
                    if kind == "audio.interrupted" and not transcript:
                        # This interruption belongs to the previous turn.
                        continue
                    if payload.get("turn_id"):
                        turn_id = payload["turn_id"]
                    if kind == "audio.started":
                        playback_id = payload.get("playback_id")
                    elif payload.get("playback_id") and playback_id is None:
                        # Completion/interruption may echo the id if the start event was missed.
                        playback_id = payload["playback_id"]
                    if payload.get("generation") is not None:
                        generation = payload["generation"]
                    if kind in {"error", "session.ended"}:
                        raise RuntimeError(f"Turn ended unexpectedly ({kind})")
                    if kind == "audio.interrupted":
                        timings["interruption"] = round(
                            (received - speech_end) * 1000, 2
                        )
                        return {
                            **timings,
                            "turn_index": turn_index,
                            "turn_id": turn_id,
                            "playback_id": playback_id,
                            "generation": generation,
                            "was_interrupted": True,
                        }
                    if kind == "audio.completed":
                        if "first_audio" not in timings or not transcript:
                            raise RuntimeError(
                                "Reply completed without a transcript or audible PCM"
                            )
                        timings["audio_completed"] = round(
                            (received - speech_end) * 1000, 2
                        )
                        await acknowledge_playback(
                            ws, payload.get("playback_id") or playback_id, audio_bytes
                        )
                        return {
                            **timings,
                            "turn_index": turn_index,
                            "turn_id": turn_id,
                            "playback_id": playback_id,
                            "generation": generation,
                            "utterance_ms": round((speech_end - first_frame_at) * 1000, 2),
                            "audio_ms": round(
                                audio_bytes / (16000 * 2) * 1000, 2
                            ),
                            "was_interrupted": False,
                        }
                    stage = {
                        "transcript.user": "transcript",
                        "assistant.delta": "first_text",
                        "assistant.completed": "llm_complete",
                    }.get(kind)
                    if not stage or stage in timings:
                        continue
                    transcript |= stage == "transcript"
                if speech_end is None:
                    raise RuntimeError("Agent responded before the utterance finished")
                timings[stage] = round((received - speech_end) * 1000, 2)
    finally:
        sender.cancel()
        await asyncio.gather(sender, return_exceptions=True)


async def benchmark(args, frames):
    origin = args.origin.rstrip("/")
    token = os.environ["ONEONE_BENCH_SESSION_TOKEN"]
    headers = {"Authorization": f"Bearer {token}"}
    results, failures, greetings = [], [], []
    async with httpx.AsyncClient(
        base_url=origin, headers=headers, timeout=20
    ) as client:

        async def session():
            path = None
            try:
                response = await client.post(
                    "/api/v1/runtime/sessions",
                    json={
                        "agent_id": args.agent,
                        "preview": not args.published,
                    },
                )
                response.raise_for_status()
                session_id = response.json()["id"]
                path = "/api/v1/runtime/sessions/" + session_id
                response = await client.post(
                    path + "/connection-ticket?transport=audio"
                )
                response.raise_for_status()
                ticket = response.json()
                url = urlsplit(origin)
                scheme = "wss" if url.scheme == "https" else "ws"
                async with connect(
                    f"{scheme}://{url.netloc}{path}/audio",
                    origin=origin,
                    additional_headers=headers,
                    subprotocols=[ticket["protocol"], "ticket." + ticket["ticket"]],
                ) as ws:
                    async with asyncio.timeout(60):
                        ready = json.loads(await ws.recv())
                        if ready["type"] != "audio.ready":
                            raise RuntimeError("Audio admission failed")
                        state = ready["session"]
                        if state["turn_count"] == 0 and any(
                            m["role"] == "agent" and m["text"]
                            for m in state["transcript"]
                        ):
                            clock = asyncio.get_running_loop().time
                            ready_at = clock()
                            greeting = None
                            audio_bytes = 0
                            while True:
                                raw = await ws.recv()
                                received = clock()
                                if isinstance(raw, bytes):
                                    audio_bytes += len(raw)
                                    continue
                                payload = json.loads(raw)
                                kind = payload["type"]
                                if kind == "audio.started":
                                    greeting = {
                                        "session_id": session_id,
                                        "playback_id": payload.get("playback_id"),
                                        "turn_id": payload.get("turn_id"),
                                        "first_audio": round(
                                            (received - ready_at) * 1000, 2
                                        ),
                                    }
                                elif kind == "audio.completed":
                                    playback_id = payload.get("playback_id")
                                    if greeting is not None:
                                        playback_id = playback_id or greeting["playback_id"]
                                        greeting["audio_completed"] = round(
                                            (received - ready_at) * 1000, 2
                                        )
                                        greetings.append(greeting)
                                    await acknowledge_playback(ws, playback_id, audio_bytes)
                                    break
                                elif kind in {"error", "session.ended"}:
                                    raise RuntimeError("Greeting failed")
                    for index in range(args.turns):
                        turn = await measure_turn(ws, frames, turn_index=index + 1)
                        results.append({**turn, "session_id": session_id})
                    await ws.send(json.dumps({"type": "end"}))
            except Exception as exc:  # noqa: BLE001 - count failed calls in the SLO report
                failures.append(
                    type(exc).__name__
                    if not isinstance(exc, RuntimeError)
                    else str(exc)
                )
            finally:
                if path:
                    try:
                        response = await client.post(path + "/end", json={})
                        response.raise_for_status()
                    except httpx.HTTPError:
                        failures.append("Session cleanup failed")

        await asyncio.gather(*(session() for _ in range(args.calls)))

    completed = [turn for turn in results if not turn["was_interrupted"]]
    percentiles = {}
    for stage in (
        "transcript",
        "first_text",
        "llm_complete",
        "first_audio",
        "audio_completed",
        "interruption",
    ):
        sample = results if stage == "interruption" else completed
        values = sorted(turn[stage] for turn in sample if stage in turn)
        if values:
            percentiles[stage] = {
                f"p{p}": values[math.ceil(len(values) * p / 100) - 1]
                for p in (50, 95, 99)
            }
    playback_ids = {
        (turn["session_id"], turn["playback_id"]) for turn in results if turn.get("playback_id")
    }
    correlation = {
        "turns_with_turn_id": sum(1 for turn in results if turn.get("turn_id")),
        "turns_with_playback_id": sum(1 for turn in results if turn.get("playback_id")),
        "distinct_playback_ids": len(playback_ids),
        "turns_with_generation": sum(1 for turn in results if turn.get("generation") is not None),
    }
    first_audio = percentiles.get("first_audio")
    passed = (
        len(completed) == args.calls * args.turns
        and not failures
        and first_audio is not None
        and first_audio["p95"] < args.target_ms
    )
    print(
        json.dumps(
            {
                "planned": args.calls * args.turns,
                "completed": len(completed),
                "interrupted": len(results) - len(completed),
                "failures": failures,
                "milliseconds": percentiles,
                "correlation": correlation,
                "greetings": greetings,
                "turns": results if getattr(args, "details", False) else [],
                "passed": passed,
            },
            indent=2,
        )
    )
    return passed


def run_offline_replay(args) -> int:
    """Drive the offline playback replay harness (SIMULATED/OFFLINE)."""
    script = Path(__file__).resolve().parent / "replay_voice.mjs"
    node = shutil.which("node") or shutil.which("node.exe")
    if node is None:
        print("Node.js is required for --replay", file=sys.stderr)
        return 2
    command = [node, str(script), "--scenario", args.replay, "--json"]
    if args.replay_delay_ms is not None:
        command += ["--delay", str(args.replay_delay_ms)]
    if args.replay_out is not None:
        command += ["--out", str(args.replay_out)]
    if args.replay_emit_audio is not None:
        command += ["--emit-audio", str(args.replay_emit_audio)]
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--origin", help="Same-origin frontend and API URL"
    )
    parser.add_argument("--agent")
    parser.add_argument(
        "--published", action="store_true", help="Use the published agent release"
    )
    parser.add_argument("--wav", type=Path)
    parser.add_argument(
        "--calls", type=int, default=1, help="Concurrent preview sessions"
    )
    parser.add_argument(
        "--turns", type=int, default=1, help="Sequential turns per session"
    )
    parser.add_argument("--target-ms", type=float, default=1200)
    parser.add_argument(
        "--replay",
        nargs="?",
        const="all",
        metavar="SCENARIO",
        help=(
            "Run the offline, deterministic playback replay harness instead of "
            "a live call. Optional scenario: all|baseline|stalls|jitter|"
            "fidelity|interruption (default: all)."
        ),
    )
    parser.add_argument(
        "--replay-delay-ms",
        type=float,
        help="Baseline delivery offset in ms for the offline replay harness",
    )
    parser.add_argument(
        "--replay-out",
        type=Path,
        help="Write the offline replay JSON report to this path",
    )
    parser.add_argument(
        "--replay-emit-audio",
        type=Path,
        help="Directory for source/rendered/reference WAV fixtures",
    )
    args = parser.parse_args()

    if args.replay is not None:
        raise SystemExit(run_offline_replay(args))

    missing = [
        name
        for name in ("origin", "agent", "wav")
        if getattr(args, name) in (None, "")
    ]
    if missing:
        parser.error("--" + ", --".join(missing) + " are required for a live run")
    if min(args.calls, args.turns, args.target_ms) <= 0:
        parser.error("Calls, turns, and target must be positive")
    raise SystemExit(0 if asyncio.run(benchmark(args, read_frames(args.wav))) else 1)
