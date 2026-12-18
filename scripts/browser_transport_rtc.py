"""Fixture-only, IPv4 loopback Opus peer. Not an application endpoint."""
import asyncio
import base64
import json
import sys

import aioice.ice
from aiortc import MediaStreamTrack, RTCConfiguration, RTCPeerConnection, RTCRtpSender, RTCSessionDescription
from av import AudioFrame

RATE = 48_000
SAMPLES = 960
FRAME_BYTES = SAMPLES * 2

# Process-local override for this fixture alone. Never gather LAN interfaces.
aioice.ice.get_host_addresses = lambda use_ipv4, use_ipv6: ["127.0.0.1"] if use_ipv4 else []


class SpeechTrack(MediaStreamTrack):
    kind = "audio"

    def __init__(self, speech):
        super().__init__()
        self.speech = speech
        self.offset = None
        self.timestamp = 0
        self.clock_start = None
        self.channel = None

    async def recv(self):
        from fractions import Fraction

        loop = asyncio.get_running_loop()
        if self.clock_start is None:
            self.clock_start = loop.time()
        else:
            target = self.clock_start + self.timestamp / RATE
            await asyncio.sleep(max(0, target - loop.time()))

        pcm = b""
        if self.offset is not None:
            pcm = self.speech[self.offset:self.offset + FRAME_BYTES]
            self.offset += len(pcm)
            if self.offset >= len(self.speech):
                self.offset = None
                if self.channel.readyState == "open":
                    self.channel.send("completed")
        frame = AudioFrame(format="s16", layout="mono", samples=SAMPLES)
        frame.planes[0].update(pcm.ljust(FRAME_BYTES, b"\x00"))
        frame.sample_rate = RATE
        frame.pts = self.timestamp
        frame.time_base = Fraction(1, RATE)
        self.timestamp += SAMPLES
        return frame


async def main():
    request = json.loads(sys.stdin.readline())
    # Ignore any offered ICE candidates. This local responder accepts only
    # peer-reflexive checks addressed to its own 127.0.0.1 host candidate.
    offer = "\r\n".join(
        line for line in request["sdp"].splitlines()
        if not line.startswith(("a=candidate:", "a=end-of-candidates"))
    ) + "\r\n"
    connection = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    track = SpeechTrack(base64.b64decode(request["speech"], validate=True))
    ended = asyncio.Event()

    @connection.on("connectionstatechange")
    async def state_changed():
        if connection.connectionState in {"closed", "failed"}:
            ended.set()

    @connection.on("datachannel")
    def control(channel):
        if channel.label != "fixture-control" or track.channel is not None:
            channel.close()
            return
        track.channel = channel

        @channel.on("close")
        def channel_closed():
            ended.set()

        @channel.on("message")
        def message(command):
            if command == "reply" and track.offset is None:
                track.offset = 0
            elif command == "interrupt" and track.offset is not None:
                track.offset = None
                channel.send("interrupted")

    try:
        await connection.setRemoteDescription(RTCSessionDescription(sdp=offer, type="offer"))
        sender = connection.addTrack(track)
        audio = next(item for item in connection.getTransceivers() if item.sender is sender)
        codecs = RTCRtpSender.getCapabilities("audio").codecs
        audio.setCodecPreferences([codec for codec in codecs if codec.mimeType == "audio/opus"])
        await connection.setLocalDescription(await connection.createAnswer())
        answer = connection.localDescription.sdp
        candidates = [line.split() for line in answer.splitlines() if line.startswith("a=candidate:")]
        if not candidates or any(c[2].lower() != "udp" or c[4] != "127.0.0.1" or c[7] != "host" for c in candidates):
            raise RuntimeError("Only loopback UDP host candidates are allowed")

        print(json.dumps({"type": "answer", "sdp": answer}), flush=True)
        try:
            await asyncio.wait_for(ended.wait(), 15)
        except TimeoutError:
            pass
    finally:
        track.stop()
        await connection.close()


if __name__ == "__main__":
    asyncio.run(main())
