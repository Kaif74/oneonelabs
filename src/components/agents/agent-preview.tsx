"use client";

import * as React from "react";
import Link from "next/link";
import {
  Mic,
  MessageSquare,
  MicOff,
  PhoneOff,
  Send,
  Volume2,
} from "lucide-react";
import type { Agent } from "@/lib/types";
import {
  createRuntimeSession,
  createConnectionTicket,
  endRuntimeSession,
  getVoiceReadiness,
  runtimeAudioSocketUrl,
  runtimeSocketUrl,
  type RuntimeCitation,
  type RuntimeEvent,
} from "@/lib/runtime-client";
import {
  createPcmPlayer,
  bufferedAudioMs,
  buildPlaybackSummaryFrame,
  STALE_AUDIO_BUFFER_MS,
  startMicrophone,
  type MicrophoneCapture,
  type PcmPlayer,
} from "@/lib/audio-client";
import { PREVIEW_SETUP_MS, armPreviewReadyDeadline } from "@/lib/preview-ready-deadline";
import { causeText, closeHint, voiceCause, voiceEngineLabel, type VoiceCause } from "@/lib/preview-voice-diagnostics";
import { recordPlaybackSummary } from "@/lib/voice-timeline";
import { previewModelSetup, previewModelText, safePreviewModel, type PreviewModelSetup } from "@/lib/preview-model";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { AgentAvatar } from "@/components/common/agent-avatar";
import {
  Sheet,
  SheetContent,
  SheetTitle,
  SheetDescription,
} from "@/components/ui/sheet";

type StartupStep = "readiness" | "microphone" | "runtime" | "handshake";

// Browsers normally dispatch close directly after error. Bound recovery for
// runtimes that report failure but never complete their close handshake.
const PREVIEW_SOCKET_CLOSE_MS = 500;
const PREVIEW_DRAIN_MS = 15_000;
// The worker relay may wait up to five seconds for a terminal response.
const PREVIEW_END_ACK_MS = 6_000;
const MANUAL_END_OUTCOME = "Preview ended";

type PreviewAttempt = {
  audio: boolean;
  phase: "opening" | "ready" | "ending" | "terminal";
  step: StartupStep;
  controller: AbortController;
  startupTimer?: number;
  readyTimer?: number;
  drainTimer?: number;
  endAckTimer?: number;
  socketErrorTimer?: number;
  voiceCause?: VoiceCause;
  endSent?: boolean;
  endFallbackStarted?: boolean;
  sessionId?: string;
  socket?: WebSocket;
  microphone?: MicrophoneCapture;
  player?: PcmPlayer;
  liveAudio: boolean;
  playbackFeedback: boolean;
  playbackSummary: boolean;
  pendingStop?: string;
  messagePending?: boolean;
};

const previewContext = React.createContext<{
  openPreview: () => void;
  closePreview: () => void;
}>({ openPreview: () => undefined, closePreview: () => undefined });

type PreviewMessage = {
  role: "user" | "agent";
  text: string;
  citations?: RuntimeCitation[];
  tools?: string[];
};

export function useAgentPreview() {
  return React.useContext(previewContext);
}

export function AgentPreviewProvider({
  agent,
  canStartPreview,
  children,
}: {
  agent: Agent;
  canStartPreview: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = React.useState(false);
  const [callState, setCallState] = React.useState<"idle" | "connecting" | "live" | "ended">("idle");
  const [seconds, setSeconds] = React.useState(0);
  const [muted, setMuted] = React.useState(false);
  const [message, setMessage] = React.useState("");
  const [messages, setMessages] = React.useState<PreviewMessage[]>([]);
  const [pendingReply, setPendingReply] = React.useState(false);
  const [streamingText, setStreamingText] = React.useState("");
  const [audioMode, setAudioMode] = React.useState(false);
  const [speaking, setSpeaking] = React.useState(false);
  const [voiceEngine, setVoiceEngine] = React.useState<{
    stt: string;
    tts: string;
    sampleRate?: number;
    player?: "worklet" | "buffer" | "pending";
    deviceRate?: number;
  } | null>(null);
  const [modelSetup, setModelSetup] = React.useState<PreviewModelSetup>({ kind: "unchecked" });
  const [requestedModel, setRequestedModel] = React.useState<string | null>(null);
  const [issue, setIssue] = React.useState<{ message: string; settings?: boolean; closeCode?: number } | null>(null);
  const [startupStep, setStartupStep] = React.useState<StartupStep>("runtime");
  const [audioNeedsGesture, setAudioNeedsGesture] = React.useState(false);
  const [staleAudio, setStaleAudio] = React.useState(false);
  const attemptRef = React.useRef<PreviewAttempt | null>(null);
  const streamingRef = React.useRef("");
  const transcriptEndRef = React.useRef<HTMLDivElement | null>(null);
  const messageRef = React.useRef<HTMLInputElement | null>(null);
  const mutedRef = React.useRef(false);
  const stopSequenceRef = React.useRef(0);
  const modelCheckRef = React.useRef(0);

  React.useEffect(() => {
    if (callState !== "live") return;
    const interval = window.setInterval(() => setSeconds((value) => value + 1), 1000);
    return () => window.clearInterval(interval);
  }, [callState]);

  React.useEffect(() => {
    transcriptEndRef.current?.scrollIntoView({ block: "nearest" });
  }, [callState, messages, pendingReply]);

  React.useEffect(() => {
    if (callState === "live" && !audioMode) messageRef.current?.focus();
  }, [callState, audioMode]);

  React.useEffect(() => () => {
    const attempt = attemptRef.current;
    if (attempt) leaveAttempt(attempt);
  }, []);

  async function checkModelSetup() {
    const check = ++modelCheckRef.current;
    setModelSetup({ kind: "checking" });
    try {
      const readiness = await getVoiceReadiness(agent.id);
      if (check === modelCheckRef.current) setModelSetup(previewModelSetup(readiness));
      return readiness;
    } catch (error) {
      if (check === modelCheckRef.current) setModelSetup({ kind: "failed" });
      throw error;
    }
  }

  React.useEffect(() => {
    if (!open || !canStartPreview) return;
    void checkModelSetup().catch(() => undefined);
    // A later start or closed sheet must not display this older result.
    return () => { modelCheckRef.current++; };
  }, [open, canStartPreview, agent.id]);

  function clearStartupTimers(attempt: PreviewAttempt) {
    window.clearTimeout(attempt.startupTimer);
    window.clearTimeout(attempt.readyTimer);
  }

  function disposeAttempt(attempt: PreviewAttempt, endOnServer = true) {
    if (attemptRef.current === attempt) attemptRef.current = null;
    clearStartupTimers(attempt);
    window.clearTimeout(attempt.drainTimer);
    window.clearTimeout(attempt.socketErrorTimer);
    window.clearTimeout(attempt.endAckTimer);
    attempt.controller.abort();
    const socket = attempt.socket;
    attempt.socket = undefined;
    if (socket) {
      socket.onmessage = socket.onclose = socket.onerror = null;
      if (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING) {
        socket.close();
      }
    }
    stopMicrophone(attempt);
    const player = attempt.player;
    attempt.player = undefined;
    player?.close();
    const id = attempt.sessionId;
    attempt.sessionId = undefined;
    if (id && endOnServer) void endRuntimeSession(id).catch(() => undefined);
  }

  function leaveAttempt(attempt: PreviewAttempt) {
    if (attempt.phase === "ending") {
      // Local media is already gone. Let this old, bounded End finish on its
      // own socket even if the sheet closes or the user opens a new preview.
      if (attemptRef.current === attempt) attemptRef.current = null;
      return;
    }
    disposeAttempt(attempt, attempt.phase !== "terminal");
  }

  function finishManualEnd(attempt: PreviewAttempt) {
    if (attempt.phase !== "ending") return;
    attempt.phase = "terminal";
    disposeAttempt(attempt, false);
  }

  function fallbackManualEnd(attempt: PreviewAttempt) {
    if (attempt.phase !== "ending" || attempt.endFallbackStarted) return;
    attempt.endFallbackStarted = true;
    window.clearTimeout(attempt.endAckTimer);
    const id = attempt.sessionId;
    if (!id) {
      finishManualEnd(attempt);
      return;
    }
    // The runtime HTTP client bounds this request. Only close the old socket
    // after the fallback settles, otherwise disconnect may finalize first.
    void endRuntimeSession(id, MANUAL_END_OUTCOME)
      .catch(() => undefined)
      .finally(() => finishManualEnd(attempt));
  }

  function beginManualEnd(attempt: PreviewAttempt) {
    attempt.phase = "ending";
    window.clearTimeout(attempt.socketErrorTimer);
    attempt.liveAudio = false;
    attempt.controller.abort();
    stopMicrophone(attempt);
    const player = attempt.player;
    attempt.player = undefined;
    player?.close();

    const socket = attempt.socket;
    if (socket?.readyState === WebSocket.OPEN) {
      try {
        socket.send(JSON.stringify({ type: "end", outcome: MANUAL_END_OUTCOME }));
        attempt.endSent = true;
        attempt.endAckTimer = window.setTimeout(() => fallbackManualEnd(attempt), PREVIEW_END_ACK_MS);
        return;
      } catch {
        // Transport failed; try the existing HTTP finish route once instead.
      }
    }
    fallbackManualEnd(attempt);
  }

  function stopMicrophone(attempt: PreviewAttempt) {
    attempt.microphone?.stop();
    attempt.microphone = undefined;
  }

  function clearReply() {
    if (attemptRef.current) attemptRef.current.messagePending = false;
    setPendingReply(false);
    setStreamingText("");
    streamingRef.current = "";
  }

  function setStep(attempt: PreviewAttempt, step: StartupStep) {
    attempt.step = step;
    setStartupStep(step);
  }

  function failAttempt(attempt: PreviewAttempt, message: string, settings = false, closeCode?: number) {
    if (attemptRef.current !== attempt) return;
    const wasReady = attempt.phase !== "opening";
    disposeAttempt(attempt);
    clearReply();
    setSpeaking(false);
    setAudioNeedsGesture(false);
    setStaleAudio(false);
    setIssue({ message, settings, closeCode });
    setCallState(wasReady ? "ended" : "idle");
  }

  function toggleMute() {
    const attempt = attemptRef.current;
    if (!attempt?.microphone || attempt.phase !== "ready") return;
    mutedRef.current = !mutedRef.current;
    setMuted(mutedRef.current);
  }

  function stopPlayback() {
    const attempt = attemptRef.current;
    if (!attempt?.audio || attempt.phase !== "ready") return;
    // Ignore already in-flight PCM after a local interruption. No queued
    // audio is replayed or automatically sent on another socket.
    attempt.liveAudio = false;
    const socket = attempt.socket;
    if (socket?.readyState === WebSocket.OPEN && !attempt.pendingStop) {
      const requestId = String(++stopSequenceRef.current);
      attempt.pendingStop = requestId;
      try {
        socket.send(JSON.stringify({ type: "interrupt", request_id: requestId }));
      } catch {
        failAttempt(attempt, "Browser voice disconnected. Your transcript is below. Start a new preview or switch to text.");
        return;
      }
    }
    attempt.player?.stop();
    setSpeaking(false);
  }

  function reset() {
    const attempt = attemptRef.current;
    if (attempt) leaveAttempt(attempt);
    setCallState("idle");
    setSeconds(0);
    mutedRef.current = false;
    setMuted(false);
    setMessage("");
    setMessages([]);
    clearReply();
    setSpeaking(false);
    setStaleAudio(false);
    setIssue(null);
    setAudioNeedsGesture(false);
    setVoiceEngine(null);
    modelCheckRef.current++;
    setModelSetup({ kind: "unchecked" });
    setRequestedModel(null);
  }

  // A refreshed workspace role can revoke access without remounting this
  // provider. Retire the owned attempt before hiding its controls.
  React.useLayoutEffect(() => {
    if (!canStartPreview && attemptRef.current) reset();
  });

  function switchMode(voice: boolean) {
    if (callState === "connecting" || callState === "live") return;
    setAudioMode(voice);
    setIssue(null);
    setAudioNeedsGesture(false);
    setStaleAudio(false);
  }

  function handleTerminal(attempt: PreviewAttempt, finishAudio: boolean) {
    if (attemptRef.current !== attempt) return;
    const first = attempt.phase !== "terminal";
    attempt.phase = "terminal";
    clearStartupTimers(attempt);
    stopMicrophone(attempt);
    clearReply();
    setCallState("ended");
    setAudioNeedsGesture(false);
    if (!attempt.audio) {
      disposeAttempt(attempt, false);
      return;
    }
    if (first) {
      attempt.drainTimer = window.setTimeout(() => {
        if (attemptRef.current === attempt) {
          disposeAttempt(attempt, false);
          setSpeaking(false);
        }
      }, PREVIEW_DRAIN_MS);
    }
    if (finishAudio) {
      attempt.player?.finish();
      void (attempt.player?.drained() ?? Promise.resolve()).then(() => {
        if (attemptRef.current === attempt) {
          disposeAttempt(attempt, false);
          setSpeaking(false);
        }
      });
    }
  }

  async function connectSocket(id: string, attempt: PreviewAttempt) {
    setStep(attempt, "handshake");
    const onReadyTimeout = () => {
      failAttempt(attempt, "The preview connection did not become ready. Start a new preview or switch modes.");
    };
    armPreviewReadyDeadline(attempt, "ticket", window, onReadyTimeout);
    const { ticket, protocol } = await createConnectionTicket(id, attempt.audio);
    if (attemptRef.current !== attempt) return;
    const socket = new WebSocket(
      attempt.audio ? runtimeAudioSocketUrl(id) : runtimeSocketUrl(id),
      [protocol, `ticket.${ticket}`],
    );
    socket.binaryType = "arraybuffer";
    attempt.socket = socket;
    armPreviewReadyDeadline(attempt, "socket", window, onReadyTimeout);
    const isCurrent = () => attemptRef.current === attempt && attempt.socket === socket;

    socket.onmessage = (event: MessageEvent<string | ArrayBuffer>) => {
      if (attempt.socket !== socket || (attempt.phase !== "ending" && !isCurrent())) return;
      if (typeof event.data !== "string") {
        if (attempt.audio && attempt.liveAudio && event.data instanceof ArrayBuffer) {
          attempt.player?.play(event.data);
        }
        return;
      }

      let payload: RuntimeEvent;
      try {
        payload = JSON.parse(event.data) as RuntimeEvent;
        if (!payload || typeof payload !== "object") return;
      } catch {
        return;
      }

      if (attempt.phase === "ending") {
        if (payload.type === "session.ended" && payload.session?.id === id &&
            payload.session.status === "ended") {
          finishManualEnd(attempt);
        }
        return;
      }

      if (payload.type === "audio.ready" || payload.type === "session.ready") {
        if (attempt.phase !== "opening" || attempt.socketErrorTimer !== undefined) return;
        if (payload.session?.id !== id || payload.session.preview !== true ||
            payload.session.agent_id !== agent.id || payload.protocol !== "oneone.runtime.v1" ||
            (attempt.audio !== (payload.type === "audio.ready")) ||
            (payload.type === "audio.ready" && (payload.format !== "pcm16" ||
             payload.channels !== 1 || payload.sample_rate !== 16000 ||
             typeof payload.stt_provider !== "string" || typeof payload.tts_provider !== "string"))) {
          failAttempt(attempt, "The runtime returned an incompatible preview connection. Try again or use text preview.");
          return;
        }
        clearStartupTimers(attempt);
        attempt.phase = "ready";
        if (payload.type === "audio.ready") {
          attempt.playbackFeedback = payload.playback_feedback === true;
          attempt.playbackSummary = payload.playback_summary === true;
          setVoiceEngine({ stt: voiceEngineLabel(payload.stt_provider), tts: voiceEngineLabel(payload.tts_provider) });
          setAudioNeedsGesture(attempt.player?.isRunning() !== true);
        }
        setCallState("live");
        return;
      }
      if (attempt.phase === "opening") {
        if (payload.type === "error") {
          if (!attempt.audio) {
            failAttempt(attempt, "The runtime could not open this preview. Check the agent’s connections, then try again.", true);
          } else {
            clearStartupTimers(attempt);
            rememberVoiceError(payload);
            // Opening errors are terminal. Give the CloseEvent a short bounded
            // chance to supply its numeric code, without waiting for readiness.
            waitForClose();
          }
        }
        return;
      }
      if (attempt.phase === "terminal" && ["error", "assistant.started", "assistant.delta", "assistant.completed", "transcript.user"].includes(payload.type)) {
        return;
      }
      if (payload.type === "assistant.started") {
        attempt.messagePending = true;
        setPendingReply(true);
        setSpeaking(false);
        streamingRef.current = "";
        setStreamingText("");
      } else if (payload.type === "transcript.user") {
        if (typeof payload.text === "string") {
          setMessages((current) => [...current, { role: "user", text: payload.text }]);
        }
      } else if (payload.type === "assistant.delta") {
        if (typeof payload.text === "string") {
          streamingRef.current += payload.text;
          setStreamingText(streamingRef.current);
        }
      } else if (payload.type === "assistant.completed") {
        clearReply();
        if (typeof payload.message?.text !== "string") {
          setIssue({ message: "The runtime returned an incomplete reply." });
          return;
        }
        if (payload.session_id === id) {
          setRequestedModel(safePreviewModel(payload.preview_requested_model));
        }
        setMessages((current) => [
          ...current,
          {
            role: "agent",
            text: payload.message.text,
            citations: Array.isArray(payload.citations)
              ? payload.citations.filter((citation) => typeof citation?.document_name === "string") : [],
            tools: Array.isArray(payload.tool_calls)
              ? payload.tool_calls.flatMap((call) => typeof call?.name === "string" ? [call.name] : []) : [],
          },
        ]);
        if (payload.session_status === "ended") handleTerminal(attempt, false);
      } else if (payload.type === "audio.started" && attempt.audio) {
        if (attempt.pendingStop) return;
        const rate = payload.sample_rate ?? 16000;
        if (!Number.isInteger(rate) || rate < 8000 || rate > 48000) {
          failAttempt(attempt, "The runtime returned an unsupported playback format. Start a new preview or use text.");
          return;
        }
        const player = attempt.player;
        player?.setSampleRate(rate);
        player?.beginReply(payload.playback_id ?? null, payload.turn_id ?? null);
        const diag = player?.diagnostics();
        setVoiceEngine((engine) => engine ? {
          ...engine, sampleRate: rate, player: diag?.player ?? engine.player,
          deviceRate: diag?.deviceRate ?? engine.deviceRate,
        } : engine);
        attempt.liveAudio = true;
        setSpeaking(true);
      } else if (payload.type === "audio.interrupted" && attempt.audio) {
        attempt.liveAudio = false;
        if (payload.request_id === attempt.pendingStop) attempt.pendingStop = undefined;
        attempt.player?.stop();
        setSpeaking(false);
        clearReply();
      } else if (payload.type === "audio.completed" && attempt.audio) {
        attempt.liveAudio = false;
        attempt.player?.finish();
        if (attempt.phase === "terminal") {
          handleTerminal(attempt, true);
        } else {
          void (attempt.player?.drained() ?? Promise.resolve()).then(() => {
            if (isCurrent() && !attempt.liveAudio) setSpeaking(false);
          });
        }
      } else if (payload.type === "session.ended" && payload.session?.id === id) {
        attempt.liveAudio = false;
        handleTerminal(attempt, true);
      } else if (payload.type === "error") {
        clearReply();
        if (attempt.audio) rememberVoiceError(payload);
        else setIssue({ message: "The runtime could not complete that request. Try again or end the preview." });
      }
    };

    function rememberVoiceError(event: { code?: string; detail?: string }) {
      attempt.voiceCause ??= voiceCause(event.code, event.detail);
      setIssue({ message: attempt.voiceCause ? causeText(attempt.voiceCause) : "The voice runtime could not complete that request." });
    }
    function waitForClose() {
      if (attempt.socketErrorTimer === undefined) {
        attempt.socketErrorTimer = window.setTimeout(disconnected, PREVIEW_SOCKET_CLOSE_MS);
      }
    }
    function disconnected(code?: number) {
      if (!isCurrent()) return;
      if (attempt.phase === "terminal") {
        attempt.socket = undefined;
        handleTerminal(attempt, true);
        return;
      }
      const message = attempt.phase === "opening"
        ? "The preview connection closed before it was ready. Start a new preview or switch modes."
        : `${attempt.audio ? "Browser voice" : "Text preview"} disconnected. Your transcript is below. Start a new preview to continue.`;
      const known = !attempt.audio ? undefined : attempt.voiceCause
        ? `First error reported in this preview: ${causeText(attempt.voiceCause)}`
        : closeHint(code);
      failAttempt(attempt, known ? `${message} ${known}` : message, false, attempt.audio ? code : undefined);
    }
    socket.onclose = (event) => {
      if (attempt.socket === socket && attempt.phase === "ending") {
        // In-process browser voice may persist End then close normally
        // without a JSON acknowledgement.
        if (attempt.endSent && event.code === 1000) finishManualEnd(attempt);
        else fallbackManualEnd(attempt);
        return;
      }
      disconnected(event.code);
    };
    socket.onerror = () => {
      if (attempt.socket === socket && attempt.phase === "ending") {
        fallbackManualEnd(attempt);
        return;
      }
      if (!isCurrent()) return;
      // Browser error events carry no cause; the subsequent close has the code.
      if (attempt.audio) waitForClose();
      else disconnected();
    };
  }

  function activateOutput(attempt: PreviewAttempt) {
    if (!attempt.player) return;
    // Called directly by Start/Enable audio, before the first awaited request.
    void attempt.player.resume().then((running) => {
      if (attemptRef.current === attempt && (attempt.phase === "opening" || attempt.phase === "ready")) {
        setAudioNeedsGesture(!running);
      }
    });
  }

  async function startCall() {
    if (!canStartPreview) return;
    const previous = attemptRef.current;
    if (previous?.phase === "opening" || previous?.phase === "ready") return;
    if (previous) leaveAttempt(previous);
    const attempt: PreviewAttempt = {
      audio: audioMode, phase: "opening", step: audioMode ? "readiness" : "runtime",
      controller: new AbortController(), liveAudio: false, playbackFeedback: false, playbackSummary: false,
    };
    attemptRef.current = attempt;
    setStep(attempt, attempt.step);
    setSeconds(0);
    setMessages([]);
    setMessage("");
    clearReply();
    setIssue(null);
    setSpeaking(false);
    setAudioNeedsGesture(false);
    setVoiceEngine(null);
    setRequestedModel(null);
    setStaleAudio(false);
    mutedRef.current = false;
    setMuted(false);
    setCallState("connecting");
    attempt.startupTimer = window.setTimeout(() => {
      failAttempt(attempt, attempt.step === "microphone"
        ? "Microphone setup timed out. Check your browser permission or use text preview."
        : "Preview setup timed out. Start a new preview or switch modes.");
    }, PREVIEW_SETUP_MS);

    try {
      if (!attempt.audio) void checkModelSetup().catch(() => undefined);
      if (attempt.audio) {
        let player: PcmPlayer;
        try {
          player = createPcmPlayer();
        } catch {
          failAttempt(attempt, "This browser could not open speaker audio. Try another browser or use text preview.");
          return;
        }
        attempt.player = player;
        activateOutput(attempt);

        const readiness = await checkModelSetup();
        if (attemptRef.current !== attempt) return;
        if (readiness.ready !== true) {
          const reason = voiceCause(readiness.code);
          failAttempt(attempt, reason ? causeText(reason) : "This draft is not ready for browser voice. Check its provider connections.", true);
          return;
        }

        player.onProgress = (progress) => {
          if (attemptRef.current !== attempt || attempt.phase === "ending") return;
          if (progress.first) {
            const diag = player.diagnostics();
            setVoiceEngine((engine) => engine ? { ...engine, player: diag.player, deviceRate: diag.deviceRate } : engine);
          }
          const socket = attempt.socket;
          if (socket?.readyState !== WebSocket.OPEN || !progress.playbackId) return;
          try {
            if (!attempt.playbackFeedback) {
              if (progress.state === "playing") return;
              const playedMs = Math.round(progress.playedSamples * 1000 / player.diagnostics().sourceRate);
              socket.send(JSON.stringify({
                type: "playback", playback_id: progress.playbackId,
                status: progress.state === "drained" ? "finished" : "cleared", played_ms: playedMs,
                ...(progress.state === "stopped" ? { position_ms: playedMs } : {}),
              }));
            } else {
              socket.send(JSON.stringify({
                type: "playback.progress", playback_id: progress.playbackId,
                state: progress.state, played_samples: progress.playedSamples,
              }));
            }
          } catch {
            // Feedback is advisory; the connection handler owns disconnects.
          }
        };
        player.onOverrun = () => {
          if (attemptRef.current !== attempt) return;
          stopPlayback();
          if (attemptRef.current === attempt) {
            setIssue({ message: "Audio playback fell behind. Ask the agent to repeat its reply." });
          }
        };
        player.onSummary = (summary) => {
          recordPlaybackSummary(summary);
          const socket = attempt.socket;
          if (attemptRef.current === attempt && attempt.phase !== "ending" &&
              attempt.playbackSummary && socket?.readyState === WebSocket.OPEN) {
            try { socket.send(JSON.stringify(buildPlaybackSummaryFrame(summary))); } catch {
              // A socket that closed during drain cannot acknowledge this summary.
            }
          }
        };
        setStep(attempt, "microphone");
        const microphone = await startMicrophone((chunk) => {
          if (attemptRef.current !== attempt || attempt.phase !== "ready") return;
          const socket = attempt.socket;
          if (socket?.readyState !== WebSocket.OPEN) return;
          if (bufferedAudioMs(socket) > STALE_AUDIO_BUFFER_MS) {
            setStaleAudio(true);
            stopMicrophone(attempt);
            return;
          }
          try {
            socket.send(mutedRef.current ? new ArrayBuffer(chunk.byteLength) : chunk);
          } catch {
            failAttempt(attempt, "Browser voice disconnected. Your transcript is below. Start a new preview or switch to text.");
          }
        }, 16000, attempt.controller.signal);
        if (attemptRef.current !== attempt) {
          microphone.stop();
          return;
        }
        attempt.microphone = microphone;
      }

      setStep(attempt, "runtime");
      const session = await createRuntimeSession({ agentId: agent.id });
      // A failed/canceled POST can finish later. End only a response proven to
      // be a preview for this agent; never close another attempt's resources.
      if (session?.preview !== true || session.agent_id !== agent.id ||
          typeof session.id !== "string" || !/^[a-zA-Z0-9_-]{1,128}$/.test(session.id)) {
        failAttempt(attempt, "The runtime did not confirm this draft preview. Try again.");
        return;
      }
      if (attemptRef.current !== attempt) {
        void endRuntimeSession(session.id).catch(() => undefined);
        return;
      }
      attempt.sessionId = session.id;
      setMessages(session.transcript
        .filter((item) => item.role === "agent" || item.role === "user")
        .map((item) => ({ role: item.role as "agent" | "user", text: item.text })));
      await connectSocket(session.id, attempt);
    } catch (error) {
      if (attemptRef.current !== attempt) return;
      const message = attempt.step === "microphone"
        ? error instanceof DOMException && ["NotAllowedError", "SecurityError"].includes(error.name)
          ? "Microphone permission was denied. Allow it in your browser or use text preview."
          : "Could not start the microphone. Check your device and browser access, or use text preview."
        : attempt.step === "readiness"
          ? "Could not check browser voice setup. Try again or use text preview."
          : "Could not start this preview. Check the agent’s connections and try again.";
      failAttempt(attempt, message);
    }
  }

  function endCall() {
    const attempt = attemptRef.current;
    if (!attempt || attempt.phase === "ending" || attempt.phase === "terminal") return;
    const canceled = attempt.phase === "opening";
    if (canceled) {
      disposeAttempt(attempt);
      modelCheckRef.current++;
      setModelSetup((setup) => setup.kind === "checking" ? { kind: "unchecked" } : setup);
    } else beginManualEnd(attempt);
    clearReply();
    setSpeaking(false);
    setStaleAudio(false);
    setAudioNeedsGesture(false);
    setIssue(canceled ? { message: "Preview setup canceled." } : null);
    setCallState(canceled ? "idle" : "ended");
  }

  function sendMessage(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const attempt = attemptRef.current;
    const text = message.trim();
    if (!text || attempt?.phase !== "ready" || attempt.messagePending) return;
    if (attempt.socket?.readyState !== WebSocket.OPEN) {
      failAttempt(attempt, "The preview is disconnected. Your transcript is below. Start a new preview to continue.");
      return;
    }
    try {
      attempt.messagePending = true;
      attempt.socket.send(JSON.stringify({ type: "user_message", text }));
      if (!attempt.audio) setMessages((current) => [...current, { role: "user", text }]);
      setMessage("");
      setPendingReply(true);
      setIssue(null);
    } catch {
      failAttempt(attempt, "This message was not confirmed. Your transcript is below. Start a new preview to continue.");
    }
  }

  function formatTimer(value: number) {
    return `${Math.floor(value / 60).toString().padStart(2, "0")}:${(value % 60).toString().padStart(2, "0")}`;
  }

  const value = { openPreview: () => setOpen(true), closePreview: () => { setOpen(false); reset(); } };

  const modeName = audioMode ? "Browser voice" : "Text preview";
  const atRest = callState === "idle" || callState === "ended";
  const status = callState === "connecting" ? {
    readiness: "Checking voice setup…",
    microphone: "Waiting for microphone permission…",
    runtime: "Creating the draft preview…",
    handshake: "Waiting for the runtime connection…",
  }[startupStep] : callState === "live"
    ? audioMode && speaking ? "Agent speaking" : `${modeName} connected`
    : callState === "ended" ? "Preview ended" : "Not started";

  return (
    <previewContext.Provider value={value}>
      {children}
      <Sheet open={open} onOpenChange={(next) => {
        setOpen(next);
        if (!next) reset();
      }}>
        <SheetContent className="max-w-[460px]">
          <div className="flex min-h-0 flex-1 flex-col">
            <div className="flex items-start gap-3 border-b border-border px-5 py-4 pr-12">
              <AgentAvatar initials={agent.initials} color={agent.color} size="md" status={agent.status} />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <SheetTitle className="truncate text-sm font-semibold">Preview {agent.name}</SheetTitle>
                  <Badge variant="purple">Current draft</Badge>
                </div>
                <SheetDescription className="mt-1 text-xs text-muted-foreground">
                  {canStartPreview
                    ? "Preview uses the saved draft and can use provider quota and save a transcript. External tools and workspace lifecycle webhooks are disabled. Fixture tests are separate."
                    : "You can view this draft, but your workspace role can’t start a preview. Ask a workspace admin if you need access."}
                </SheetDescription>
              </div>
            </div>

            <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-5">
              {canStartPreview && <section className="space-y-3 rounded-xl border border-border bg-surface-subtle p-4" aria-label="Preview controls">
                {atRest ? (
                  <>
                    <div role="group" aria-label="Preview mode" className="flex flex-wrap gap-2">
                      <Button size="sm" variant={!audioMode ? "primary" : "secondary"} aria-pressed={!audioMode}
                        onClick={() => switchMode(false)}>
                        <MessageSquare aria-hidden="true" className="size-3.5" /> Text preview
                      </Button>
                      <Button size="sm" variant={audioMode ? "primary" : "secondary"} aria-pressed={audioMode}
                        onClick={() => switchMode(true)}>
                        <Mic aria-hidden="true" className="size-3.5" /> Browser voice
                      </Button>
                    </div>
                    <p className="text-xs leading-relaxed text-muted-foreground">
                      {audioMode
                        ? "Speak through your browser, not a phone line. We check voice setup before asking for the microphone."
                        : "Type to the agent. Text preview does not request your microphone."}
                    </p>
                    {callState === "ended" && (
                      <p className="text-xs text-muted-foreground">Starting again creates a new preview, not a reconnection to this transcript.</p>
                    )}
                    <Button variant="primary" onClick={() => void startCall()}>
                      {callState === "ended" ? "Start a new " : "Start "}{audioMode ? "browser voice preview" : "text preview"}
                    </Button>
                  </>
                ) : (
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p role="status" className="text-xs font-medium">{status}</p>
                    {callState === "live" && <span className="font-mono text-xs text-muted-foreground" aria-label="Elapsed time">{formatTimer(seconds)}</span>}
                  </div>
                )}

                {callState === "connecting" && (
                  <Button variant="outline" size="sm" onClick={endCall}>Cancel setup</Button>
                )}
                {callState === "live" && (
                  <div className="flex flex-wrap items-center gap-2">
                    {audioMode && (
                      <>
                        <Button variant="secondary" size="sm" onClick={toggleMute} aria-label="Mute microphone" aria-pressed={muted} disabled={staleAudio}>
                          {muted ? <MicOff aria-hidden="true" className="size-3.5" /> : <Mic aria-hidden="true" className="size-3.5" />}
                          {muted ? "Unmute microphone" : "Mute microphone"}
                        </Button>
                        <Button variant="secondary" size="sm" onClick={stopPlayback} disabled={!speaking}>
                          <Volume2 aria-hidden="true" className="size-3.5" /> Stop playback
                        </Button>
                      </>
                    )}
                    <Button variant="danger" size="sm" onClick={endCall}>
                      <PhoneOff aria-hidden="true" className="size-3.5" /> End preview
                    </Button>
                  </div>
                )}
                {audioMode && audioNeedsGesture && !atRest && (
                  <div className="space-y-2 rounded-lg border border-border bg-surface p-2 text-xs">
                    <p>Your browser has not enabled speaker audio.</p>
                    <Button size="sm" variant="outline" onClick={() => {
                      const attempt = attemptRef.current;
                      if (attempt) activateOutput(attempt);
                    }}>Enable audio</Button>
                  </div>
                )}
                {staleAudio && callState === "live" && (
                  <p role="alert" className="rounded-lg border border-warning/25 bg-warning-soft p-2 text-xs text-warning">
                    The connection fell behind and microphone capture stopped. End this preview and start a new one to talk again.
                  </p>
                )}
                {issue && (
                  <div role={issue.message === "Preview setup canceled." ? "status" : "alert"}
                    className="space-y-2 rounded-lg border border-warning/25 bg-warning-soft p-2 text-xs text-warning">
                    <p>{issue.message}{issue.closeCode !== undefined && ` (Socket close ${issue.closeCode})`}</p>
                    {issue.settings && (
                      <Link href="/settings?section=providers" onClick={reset} className="font-medium underline">Open AI connections</Link>
                    )}
                    {audioMode && atRest && (
                      <Button size="sm" variant="outline" className="ml-2" onClick={() => switchMode(false)}>Switch to text preview</Button>
                    )}
                  </div>
                )}
              </section>}

              {canStartPreview && (messages.length > 0 || callState === "live" || callState === "ended" || pendingReply) && (
                <section className="space-y-2" aria-label="Transcript section">
                  <h3 className="text-xs font-semibold">Transcript</h3>
                  <div role="log" aria-label="Preview transcript" className="space-y-3">
                    {messages.length === 0 && !pendingReply && (
                      <p className="text-xs text-muted-foreground">{callState === "live"
                        ? audioMode ? "Speak or type a message to begin." : "Type a message to begin."
                        : "No messages were received."}</p>
                    )}
                    {messages.map((item, index) => {
                      const sources = item.citations?.map((citation) => citation.document_name)
                        .filter((name, sourceIndex, all) => all.indexOf(name) === sourceIndex);
                      return (
                        <div key={`${item.role}-${index}`} className={item.role === "agent"
                          ? "flex items-start gap-2" : "flex flex-row-reverse items-start gap-2"}>
                          {item.role === "agent" ? <AgentAvatar initials={agent.initials} color={agent.color} size="sm" />
                            : <span aria-hidden="true" className="grid size-7 shrink-0 place-items-center rounded-full bg-surface-strong text-[10px]">You</span>}
                          <div className={item.role === "agent"
                            ? "min-w-0 max-w-[290px] rounded-xl border border-border bg-surface px-3 py-2 text-xs leading-relaxed"
                            : "min-w-0 max-w-[290px] rounded-xl bg-foreground px-3 py-2 text-xs leading-relaxed text-white"}>
                            <span className="sr-only">{item.role === "agent" ? agent.name : "You"}: </span>
                            <div className="break-words">{item.text}</div>
                            {sources?.length || item.tools?.length ? <div className="mt-2 flex flex-wrap gap-1 border-t border-border/60 pt-1.5">
                              {sources?.map((name) => <span key={name} className="max-w-full truncate rounded bg-surface-subtle px-1.5 py-0.5 text-[9px] text-muted-foreground">{name}</span>)}
                              {item.tools?.map((name, index) => <span key={`${name}-${index}`} className="rounded bg-surface-subtle px-1.5 py-0.5 text-[9px] text-muted-foreground">tool · {name}</span>)}
                            </div> : null}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                  {pendingReply && (
                    <p className="rounded-lg border border-border bg-surface p-2 text-xs text-muted-foreground">
                      <span role="status" className={streamingText ? "sr-only" : undefined}>Agent is replying…</span>
                      {streamingText && <span>{streamingText}</span>}
                    </p>
                  )}
                  <div ref={transcriptEndRef} />
                </section>
              )}
            </div>

            {canStartPreview && callState === "live" && (
              <form className="flex items-end gap-2 border-t border-border p-4" onSubmit={sendMessage}>
                <label className="min-w-0 flex-1 space-y-1 text-xs font-medium">
                  Message
                  <input ref={messageRef} value={message} onChange={(event) => setMessage(event.target.value)}
                    placeholder="Type a message" className="h-9 w-full rounded-lg border border-border bg-surface px-2 text-xs outline-offset-2" />
                </label>
                <Button variant="primary" type="submit" disabled={pendingReply || !message.trim()}>
                  <Send aria-hidden="true" className="size-3.5" /> Send
                </Button>
              </form>
            )}
            {canStartPreview && (
              <section className="space-y-1 border-t border-border px-5 py-3 text-xs text-muted-foreground"
                aria-label="Preview setup">
                <p aria-live="polite" className="break-words">{previewModelText(modelSetup, requestedModel)}</p>
                {audioMode && voiceEngine && (callState === "live" || callState === "ended") ? (
                  <p>
                    {callState === "ended" ? "Last preview voice" : "Active voice"}:
                    {" Recognition: "}{voiceEngine.stt} · Speech: {voiceEngine.tts}
                    {voiceEngine.sampleRate ? <> · {voiceEngine.sampleRate / 1000} kHz playback</> : null}
                  </p>
                ) : audioMode && modelSetup.kind === "checked" && !modelSetup.voiceReady ? (
                  <p>Browser voice unavailable</p>
                ) : null}
              </section>
            )}
          </div>
        </SheetContent>
      </Sheet>
    </previewContext.Provider>
  );
}
