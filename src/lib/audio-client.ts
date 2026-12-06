"use client";

/**
 * Minimal browser audio helpers for the preview: microphone capture as mono
 * PCM16 at 16 kHz, and queued playback of PCM16 chunks from the runtime.
 */

export interface MicrophoneCapture {
  stop: () => void;
}

function floatToPcm16(samples: Float32Array): Int16Array {
  const pcm = new Int16Array(samples.length);
  for (let index = 0; index < samples.length; index += 1) {
    const sample = Math.max(-1, Math.min(1, samples[index]));
    pcm[index] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
  }
  return pcm;
}

function resample(samples: Float32Array, from: number, to: number): Float32Array {
  if (from === to) return samples;
  const ratio = from / to;
  const length = Math.max(1, Math.floor(samples.length / ratio));
  const output = new Float32Array(length);
  for (let index = 0; index < length; index += 1) {
    const position = index * ratio;
    const lower = Math.floor(position);
    const upper = Math.min(lower + 1, samples.length - 1);
    const fraction = position - lower;
    output[index] = samples[lower] * (1 - fraction) + samples[upper] * fraction;
  }
  return output;
}

function createContext(sampleRate: number): AudioContext {
  try {
    return new AudioContext({ sampleRate });
  } catch {
    return new AudioContext();
  }
}

/**
 * Output context for the reply player. Rendered at the device's native rate so
 * Web Audio resamples our 16 kHz buffers; forcing a non-native context rate can
 * leave some output devices silent even though the graph is running.
 */
function createOutputContext(bufferRate: number): AudioContext {
  try {
    return new AudioContext();
  } catch {
    return createContext(bufferRate);
  }
}

export async function startMicrophone(
  onChunk: (chunk: ArrayBuffer) => void,
  sampleRate = 16000
): Promise<MicrophoneCapture> {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error("Microphone capture is not available in this browser.");
  }
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: {
      channelCount: 1,
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    },
  });

  const context = createContext(sampleRate);
  try {
    await context.resume();
    if (context.audioWorklet && context.sampleRate === sampleRate) {
      try {
        await context.audioWorklet.addModule("/voice-capture.js");
        const capture = new AudioWorkletNode(context, "voice-capture");
        const source = context.createMediaStreamSource(stream);
        capture.port.onmessage = (event: MessageEvent<ArrayBuffer>) => onChunk(event.data);
        source.connect(capture);
        // The worklet's output is silent. Connecting it keeps the graph rendering.
        capture.connect(context.destination);
        return {
          stop() {
            capture.port.onmessage = null;
            capture.port.close();
            source.disconnect();
            capture.disconnect();
            stream.getTracks().forEach((track) => track.stop());
            void context.close();
          },
        };
      } catch {
        // Some embedded browsers expose audioWorklet but cannot load modules.
      }
    }
  } catch (error) {
    stream.getTracks().forEach((track) => track.stop());
    void context.close();
    throw error;
  }
  const source = context.createMediaStreamSource(stream);
  const processor = context.createScriptProcessor(context.sampleRate === sampleRate ? 512 : 2048, 1, 1);
  const mute = context.createGain();
  mute.gain.value = 0;

  processor.onaudioprocess = (event) => {
    if (context.state !== "running") return;
    const input = event.inputBuffer.getChannelData(0);
    const prepared =
      context.sampleRate === sampleRate ? input : resample(input, context.sampleRate, sampleRate);
    onChunk(floatToPcm16(prepared).buffer as ArrayBuffer);
  };

  source.connect(processor);
  processor.connect(mute);
  mute.connect(context.destination);

  return {
    stop() {
      processor.onaudioprocess = null;
      processor.disconnect();
      source.disconnect();
      mute.disconnect();
      stream.getTracks().forEach((track) => track.stop());
      void context.close();
    },
  };
}

export interface PcmPlayer {
  setSampleRate: (rate: number) => void;
  play: (chunk: ArrayBuffer) => void;
  finish: () => void;
  stop: () => void;
  close: () => void;
  resume: () => void;
  /** Resolves when every scheduled chunk has played or been stopped. */
  drained: () => Promise<void>;
}

const INITIAL_PLAYBACK_LEAD = 0.06;
const MAX_PLAYBACK_LEAD = 0.12;
const PLAYBACK_LEAD_INCREASE = 0.02;
const PLAYBACK_LEAD_DECREASE = 0.01;

export function createPcmPlayer(sampleRate = 16000): PcmPlayer {
  const context = createOutputContext(sampleRate);
  const sources = new Set<AudioBufferSourceNode>();
  let drainWaiters: Array<() => void> = [];
  let nextStart = context.currentTime;
  let playbackLead = INITIAL_PLAYBACK_LEAD;
  let receiving = false;
  let underrun = false;
  let worklet: AudioWorkletNode | undefined;
  let playbackStarted = false;
  let closed = false;
  let revision = 0;
  let workletPending = false;

  function settleDrain() {
    if (sources.size > 0 || workletPending) return;
    const waiters = drainWaiters;
    drainWaiters = [];
    for (const resolve of waiters) resolve();
  }

  function stop() {
    worklet?.port.postMessage({ type: "stop" });
    revision += 1;
    workletPending = false;
    for (const source of sources) {
      try {
        source.stop();
      } catch {
        // The source may have already finished.
      }
    }
    sources.clear();
    nextStart = context.currentTime;
    receiving = false;
    underrun = false;
    settleDrain();
  }

  // Keep the scheduled-buffer player available if the browser cannot load a
  // worklet, or the first reply arrives before loading finishes.
  if (context.audioWorklet) {
    void context.audioWorklet.addModule("/voice-playback.js").then(() => {
      if (closed || playbackStarted) return;
      const node = new AudioWorkletNode(context, "voice-playback", {
        numberOfInputs: 0,
        outputChannelCount: [1],
      });
      node.port.onmessage = (event: MessageEvent<number>) => {
        if (event.data !== revision) return;
        workletPending = false;
        settleDrain();
      };
      node.onprocessorerror = () => {
        node.disconnect();
        node.port.close();
        worklet = undefined;
        workletPending = false;
        settleDrain();
      };
      node.connect(context.destination);
      worklet = node;
    }).catch(() => undefined);
  }

  return {
    setSampleRate(rate) {
      sampleRate = rate;
    },
    play(chunk) {
      if (chunk.byteLength < 2) return;
      if (context.state === "suspended") void context.resume();
      playbackStarted = true;
      if (worklet) {
        workletPending = true;
        worklet.port.postMessage({ type: "pcm", chunk, rate: sampleRate, revision: ++revision }, [chunk]);
        return;
      }
      const usable = chunk.byteLength - (chunk.byteLength % 2);
      const pcm = new Int16Array(chunk, 0, usable / 2);
      const buffer = context.createBuffer(1, pcm.length, sampleRate);
      const channel = buffer.getChannelData(0);
      for (let index = 0; index < pcm.length; index += 1) {
        channel[index] = pcm[index] / 0x8000;
      }
      const source = context.createBufferSource();
      source.buffer = buffer;
      source.connect(context.destination);
      const now = context.currentTime;
      if (nextStart <= now && receiving) {
        underrun = true;
        playbackLead = Math.min(MAX_PLAYBACK_LEAD, playbackLead + PLAYBACK_LEAD_INCREASE);
      }
      // Keep scheduled audio contiguous. Add headroom only when starting from
      // silence, including recovery when a delayed chunk missed its deadline.
      const startAt = nextStart > now ? nextStart : now + playbackLead;
      source.start(startAt);
      nextStart = startAt + buffer.duration;
      receiving = true;
      sources.add(source);
      source.onended = () => {
        sources.delete(source);
        settleDrain();
      };
    },
    finish() {
      worklet?.port.postMessage({ type: "finish" });
      if (receiving && !underrun) {
        playbackLead = Math.max(INITIAL_PLAYBACK_LEAD, playbackLead - PLAYBACK_LEAD_DECREASE);
      }
      receiving = false;
      underrun = false;
    },
    stop,
    close() {
      closed = true;
      stop();
      worklet?.disconnect();
      worklet?.port.close();
      void context.close();
    },
    resume() {
      void context.resume();
    },
    drained() {
      if (sources.size === 0) return Promise.resolve();
      return new Promise<void>((resolve) => drainWaiters.push(resolve));
    },
  };
}
