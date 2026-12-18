// This script is served only by the local comparison runner.
const rate = 48_000;
const monitorMs = 650;
const triggerMs = 340;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const round = (seconds) => Math.round(seconds * 10_000) / 10;

async function until(check, name, timeoutMs = 4_000) {
  const deadline = performance.now() + timeoutMs;
  while (performance.now() < deadline) {
    const value = check();
    if (value) return value;
    await sleep(10);
  }
  throw new Error(name + " timed out");
}

async function mediaContext() {
  const context = new AudioContext({ sampleRate: rate });
  try {
    await context.resume();
    if (context.sampleRate !== rate) throw new Error("48 kHz graph unavailable");
    return context;
  } catch (error) {
    await context.close();
    throw error;
  }
}

async function meterFor(context) {
  await context.audioWorklet.addModule("/transport-meter.js");
  const node = new AudioWorkletNode(context, "transport-meter", {
    numberOfInputs: 1,
    numberOfOutputs: 1,
    outputChannelCount: [1],
  });
  const windows = [];
  node.port.onmessage = ({ data }) => windows.push(data);
  node.connect(context.destination);
  return { node, windows };
}

async function webSocketArm(context, tap) {
  let socket, node, interrupted = false, completed = false;
  try {
    // Use the repo's actual worklet. The fixture is already at device rate.
    await context.audioWorklet.addModule("/voice-playback.js");
    node = new AudioWorkletNode(context, "voice-playback", {
      numberOfInputs: 0,
      outputChannelCount: [1],
    });
    node.connect(tap);
    socket = new WebSocket("ws://" + location.host + "/wire");
    socket.binaryType = "arraybuffer";
    socket.onmessage = ({ data }) => {
      if (data === "started") {
        node.port.postMessage({ type: "begin", playbackId: "fixture", sourceRate: rate });
      } else if (data === "interrupted") {
        node.port.postMessage({ type: "stop" });
        interrupted = true;
      } else if (data === "completed") {
        node.port.postMessage({ type: "finish" });
        completed = true;
      } else if (data instanceof ArrayBuffer) {
        node.port.postMessage({ type: "pcm", chunk: data, rate }, [data]);
      }
    };
    await until(() => socket.readyState === WebSocket.OPEN, "WebSocket open", 2_000);
    return {
      request: (type) => socket.send(type),
      interrupted: () => interrupted,
      completed: () => completed,
      stats: async () => ({}),
      async close() {
        socket.close(1000);
        node.disconnect();
        node.port.close();
        await until(() => socket.readyState === WebSocket.CLOSED, "WebSocket close", 500);
      },
    };
  } catch (error) {
    socket?.close();
    node?.disconnect();
    node?.port.close();
    throw error;
  }
}

async function webRtcArm(context, tap) {
  const receiver = new RTCPeerConnection({ iceServers: [], bundlePolicy: "max-bundle" });
  let remoteNode, remoteAudio, interrupted = false, completed = false;
  const close = () => {
    receiver.close();
    remoteNode?.disconnect();
    if (remoteAudio) {
      remoteAudio.pause();
      remoteAudio.srcObject = null;
      remoteAudio.remove();
    }
  };
  try {
    receiver.addTransceiver("audio", { direction: "recvonly" });
    receiver.ontrack = ({ track }) => {
      const stream = new MediaStream([track]);
      remoteAudio = document.createElement("audio");
      remoteAudio.muted = true;
      remoteAudio.srcObject = stream;
      document.body.appendChild(remoteAudio);
      void remoteAudio.play().catch(() => {});
      remoteNode = context.createMediaStreamSource(stream);
      remoteNode.connect(tap);
    };
    const control = receiver.createDataChannel("fixture-control");
    control.onmessage = ({ data }) => {
      if (data === "interrupted") interrupted = true;
      if (data === "completed") completed = true;
    };
    await receiver.setLocalDescription(await receiver.createOffer());
    // No client candidates are sent to the peer. Chromium initiates a
    // peer-reflexive ICE check against the single loopback responder.
    const offer = receiver.localDescription.sdp.split("\r\n").filter((line) =>
      !line.startsWith("a=candidate:") && !line.startsWith("a=end-of-candidates")).join("\r\n");
    const response = await fetch("/rtc-offer", {
      method: "POST",
      body: JSON.stringify({ sdp: offer }),
      signal: AbortSignal.timeout(6_000),
    });
    if (!response.ok) throw new Error("Loopback WebRTC answer failed");
    const answer = await response.json();
    const candidates = answer.sdp.split("\r\n").filter((line) => line.startsWith("a=candidate:"));
    if (answer.type !== "answer" || !candidates.length || candidates.some((line) =>
      !/^a=candidate:\S+ \d+ udp \d+ 127\.0\.0\.1 \d+ typ host(?: |$)/i.test(line))) {
      throw new Error("Refusing a non-loopback WebRTC answer");
    }
    await receiver.setRemoteDescription(answer);
    await until(() => remoteNode && control.readyState === "open", "WebRTC media/control open");
    return {
      request: (type) => control.send(type),
      interrupted: () => interrupted,
      completed: () => completed,
      async stats() {
        const stats = await receiver.getStats();
        const values = [...stats.values()];
        const input = values.find((entry) => entry.type === "inbound-rtp" && entry.kind === "audio");
        const selected = values.find((entry) => entry.type === "transport" && entry.selectedCandidatePairId);
        const pair = stats.get(selected?.selectedCandidatePairId);
        const remote = stats.get(pair?.remoteCandidateId);
        return {
          codec: stats.get(input?.codecId)?.mimeType ?? null,
          receivedRtpPackets: input?.packetsReceived ?? 0,
          loopbackUdp: remote?.address === "127.0.0.1" && remote?.protocol === "udp",
        };
      },
      close,
    };
  } catch (error) {
    close();
    throw error;
  }
}

async function trial(transport) {
  const context = await mediaContext();
  let tap, arm;
  try {
    tap = await meterFor(context);
    arm = await (transport === "websocket" ? webSocketArm(context, tap.node) : webRtcArm(context, tap.node));
    const requestTime = context.currentTime;
    arm.request("reply");
    const first = await until(() => tap.windows.find((entry) => entry.active && entry.end > requestTime), "First rendered speech");
    await sleep(triggerMs);
    const interruptTime = context.currentTime;
    arm.request("interrupt");
    await until(() => arm.interrupted(), "Interrupt acknowledgment");
    await until(() => tap.windows.at(-1)?.end >= interruptTime + monitorMs / 1000, "Rendered silence observation");
    const active = tap.windows.filter((entry) => entry.active && entry.end > requestTime);
    const last = active.at(-1);
    const latestPreInterrupt = active.findLast((entry) => entry.begin <= interruptTime);
    const beforeCommand = latestPreInterrupt && latestPreInterrupt.end >= interruptTime - 0.12;
    const quietTailMs = round(tap.windows.at(-1).end - last.end);
    const network = await arm.stats();
    const valid = Boolean(beforeCommand && quietTailMs >= 160 && !arm.completed() &&
      (transport === "websocket" || (network.loopbackUdp && network.codec === "audio/opus" && network.receivedRtpPackets > 0)));
    return {
      transport,
      valid,
      requestToRenderedSpeechMs: round(Math.max(0, first.begin - requestTime)),
      commandToLastActiveRenderMs: round(Math.max(0, last.end - interruptTime)),
      observedQuietTailMs: quietTailMs,
      preInterruptSpeechConfirmed: Boolean(beforeCommand),
      ...network,
    };
  } finally {
    try {
      await arm?.close();
    } finally {
      tap?.node.disconnect();
      tap?.node.port.close();
      await context.close();
    }
  }
}

document.querySelector("button").onclick = async () => {
  const trials = [];
  try {
    const pairs = await fetch("/pairs.json").then((response) => response.json());
    for (let pair = 0; pair < pairs; pair++) {
      for (const transport of pair % 2 ? ["webrtc", "websocket"] : ["websocket", "webrtc"]) {
        trials.push({ pair: pair + 1, ...await trial(transport) });
      }
    }
    window.fixtureResult = { trials };
  } catch (error) {
    window.fixtureResult = { trials, error: error instanceof Error ? error.message : "Fixture failed" };
  }
};
window.fixtureLoaded = true;
