"use client";

/**
 * Minimal browser audio helpers for the preview: microphone capture as mono
 * PCM16 at 16 kHz, and queued playback of PCM16 chunks from the runtime.
 */

export interface MicrophoneCapture {
  stop: () => void;
}

/** Caller capture is mono PCM16 at 16 kHz, so one millisecond is 32 bytes. */
export const AUDIO_BYTES_PER_MS = 32;

/**
 * Stop capture and offer a fresh connection once the socket is this far behind.
 * A stalled transport cannot deliver stale audio usefully, so the caller is
 * asked to reconnect rather than hearing a delayed reply.
 */
export const STALE_AUDIO_BUFFER_MS = 1500;

/** Convert queued outgoing audio bytes into playback time. */
export function bufferedAudioMs(socket: WebSocket): number {
  return socket.bufferedAmount / AUDIO_BYTES_PER_MS;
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

export interface PcmPlayerStats {
  /** Total audio scheduled for this reply, including chunks still queued. */
  scheduledMs: number;
  /** Estimated audio actually delivered to the output device. */
  playedMs: number;
  /** Wall-clock timestamp of the first scheduled chunk, or null. */
  firstAudioAt: number | null;
}

interface ReplyPlayback {
  scheduledSeconds: number;
  playedSeconds: number;
  firstAudioAt: number | null;
  cleared: boolean;
  pending: number;
  sources: Map<AudioBufferSourceNode, { start: number; duration: number }>;
}

type PlaybackResult = "finished" | "cleared";

export interface PcmPlayer {
  /** Start a new reply. Subsequent chunks belong to this playback id. */
  setSampleRate: (rate: number) => void;
  finish: () => void;
  beginReply: (playbackId: string) => void;
  play: (chunk: ArrayBuffer) => void;
  stop: () => void;
  close: () => void;
  resume: () => void;
  /**
   * Resolves when every scheduled chunk has played or been stopped. Pass a
   * playback id to wait for one reply even when a later reply is queued.
   */
  drained: (playbackId?: string) => Promise<PlaybackResult>;
  /** Per-reply playback instrumentation. */
  stats: (playbackId?: string) => PcmPlayerStats;
}

const UNKNOWN_REPLY = "unknown";

export function createPcmPlayer(sampleRate = 16000): PcmPlayer {
  const context = createOutputContext(sampleRate);
  const replies = new Map<string, ReplyPlayback>();
  const replyOrder: string[] = [];
  let currentReply = UNKNOWN_REPLY;
  let nextStart = context.currentTime;
  let worklet: AudioWorkletNode | undefined;
  let playbackStarted = false;
  let closed = false;
  let revision = 0;
  const chunks = new Map<number, { reply: ReplyPlayback; rate: number; played: number }>();
  let playbackLead = 0.06;
  let drainWaiters: Array<{
    playbackId: string | null;
    resolve: (result: PlaybackResult) => void;
  }> = [];

  function replyFor(playbackId: string): ReplyPlayback {
    let reply = replies.get(playbackId);
    if (!reply) {
      reply = {
        scheduledSeconds: 0,
        playedSeconds: 0,
        firstAudioAt: null,
        cleared: false,
        pending: 0,
        sources: new Map(),
      };
      replies.set(playbackId, reply);
      replyOrder.push(playbackId);
    }
    return reply;
  }

  function evictFinishedReplies() {
    // Long calls must not retain one bucket per reply forever.
    while (replyOrder.length >= 32) {
      const index = replyOrder.findIndex(
        (playbackId) =>
          playbackId !== currentReply &&
          pendingSources(playbackId) === 0
      );
      if (index < 0) return;
      const [playbackId] = replyOrder.splice(index, 1);
      replies.delete(playbackId);
    }
  }

  function pendingSources(playbackId: string | null): number {
    if (playbackId === null) {
      let count = 0;
      for (const reply of replies.values()) count += reply.sources.size + reply.pending;
      return count;
    }
    const reply = replies.get(playbackId);
    return reply ? reply.sources.size + reply.pending : 0;
  }

  function settleDrain() {
    const ready = drainWaiters.filter(
      (waiter) => pendingSources(waiter.playbackId) === 0
    );
    if (ready.length === 0) return;
    drainWaiters = drainWaiters.filter(
      (waiter) => pendingSources(waiter.playbackId) !== 0
    );
    for (const waiter of ready) waiter.resolve(resultFor(waiter.playbackId));
  }

  function resultFor(playbackId: string | null): PlaybackResult {
    return replies.get(playbackId ?? currentReply)?.cleared ? "cleared" : "finished";
  }

  function playedAt(reply: ReplyPlayback, now: number): number {
    let played = reply.playedSeconds;
    for (const { start, duration } of reply.sources.values()) {
      played += Math.min(duration, Math.max(0, now - start));
    }
    return played;
  }

  function stop() {
    worklet?.port.postMessage({ type: "stop" });
    chunks.clear();
    const now = context.currentTime;
    for (const [playbackId, reply] of replies) {
      if (playbackId === currentReply || reply.sources.size > 0 || reply.pending) reply.cleared = true;
      reply.pending = 0;
      if (reply.sources.size === 0) continue;
      reply.playedSeconds = playedAt(reply, now);
      const sources = [...reply.sources.keys()];
      reply.sources.clear();
      for (const source of sources) {
        try {
          source.stop();
        } catch {
          // The source may have already finished.
        }
      }
    }
    nextStart = now;
    settleDrain();
  }

  if (context.audioWorklet) {
    void context.audioWorklet.addModule("/voice-playback.js").then(() => {
      if (closed || playbackStarted) return;
      const node = new AudioWorkletNode(context, "voice-playback", {
        numberOfInputs: 0,
        outputChannelCount: [1],
      });
      node.port.onmessage = (event: MessageEvent<{
        revision: number; consumed: number; complete: boolean;
      }>) => {
        const { revision, consumed, complete } = event.data;
        const chunk = chunks.get(revision);
        if (!chunk) return;
        chunk.reply.playedSeconds += (consumed - chunk.played) / chunk.rate;
        chunk.played = consumed;
        if (complete) {
          chunks.delete(revision);
          chunk.reply.pending -= 1;
          settleDrain();
        }
      };
      node.onprocessorerror = () => {
        node.disconnect();
        node.port.close();
        worklet = undefined;
        stop();
      };
      node.connect(context.destination);
      worklet = node;
    }).catch(() => undefined);
  }

  return {
    setSampleRate(rate) {
      sampleRate = rate;
    },
    finish() {
      worklet?.port.postMessage({ type: "finish" });
    },
    beginReply(playbackId) {
      currentReply = playbackId;
      evictFinishedReplies();
      replyFor(playbackId);
    },
    play(chunk) {
      if (chunk.byteLength < 2) return;
      if (context.state === "suspended") void context.resume();
      const reply = replyFor(currentReply);
      playbackStarted = true;
      if (worklet) {
        reply.firstAudioAt ??= performance.now();
        reply.scheduledSeconds += Math.floor(chunk.byteLength / 2) / sampleRate;
        reply.pending += 1;
        chunks.set(++revision, { reply, rate: sampleRate, played: 0 });
        worklet.port.postMessage({ type: "pcm", chunk, rate: sampleRate, revision }, [chunk]);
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
      if (nextStart < now && reply.sources.size > 0) playbackLead = Math.min(0.12, playbackLead + 0.02);
      const startAt = nextStart > now ? nextStart : now + playbackLead;
      if (reply.firstAudioAt === null) {
        reply.firstAudioAt = performance.now();
      }
      source.start(startAt);
      nextStart = startAt + buffer.duration;
      reply.scheduledSeconds += buffer.duration;
      reply.sources.set(source, { start: startAt, duration: buffer.duration });
      source.onended = () => {
        if (reply.sources.delete(source)) reply.playedSeconds += buffer.duration;
        settleDrain();
      };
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
    drained(playbackId) {
      const target = playbackId ?? null;
      if (pendingSources(target) === 0) return Promise.resolve(resultFor(target));
      return new Promise<PlaybackResult>((resolve) =>
        drainWaiters.push({ playbackId: target, resolve })
      );
    },
    stats(playbackId) {
      const reply = replies.get(playbackId ?? currentReply);
      if (!reply) {
        return { scheduledMs: 0, playedMs: 0, firstAudioAt: null };
      }
      return {
        scheduledMs: Math.round(reply.scheduledSeconds * 1000),
        playedMs: Math.round(playedAt(reply, context.currentTime) * 1000),
        firstAudioAt: reply.firstAudioAt,
      };
    },
  };
}
