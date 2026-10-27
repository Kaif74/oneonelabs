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
  await context.resume();
  const source = context.createMediaStreamSource(stream);
  const processor = context.createScriptProcessor(2048, 1, 1);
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
  play: (chunk: ArrayBuffer) => void;
  stop: () => void;
  close: () => void;
  resume: () => void;
}

export function createPcmPlayer(sampleRate = 16000): PcmPlayer {
  const context = createContext(sampleRate);
  const sources = new Set<AudioBufferSourceNode>();
  let nextStart = context.currentTime;

  function stop() {
    for (const source of sources) {
      try {
        source.stop();
      } catch {
        // The source may have already finished.
      }
    }
    sources.clear();
    nextStart = context.currentTime;
  }

  return {
    play(chunk) {
      if (chunk.byteLength < 2) return;
      const pcm = new Int16Array(chunk);
      const buffer = context.createBuffer(1, pcm.length, sampleRate);
      const channel = buffer.getChannelData(0);
      for (let index = 0; index < pcm.length; index += 1) {
        channel[index] = pcm[index] / 0x8000;
      }
      const source = context.createBufferSource();
      source.buffer = buffer;
      source.connect(context.destination);
      const startAt = Math.max(context.currentTime + 0.02, nextStart);
      source.start(startAt);
      nextStart = startAt + buffer.duration;
      sources.add(source);
      source.onended = () => sources.delete(source);
    },
    stop,
    close() {
      stop();
      void context.close();
    },
    resume() {
      void context.resume();
    },
  };
}
