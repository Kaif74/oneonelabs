"use client";

import * as React from "react";
import Link from "next/link";
import {
  AudioLines,
  Mic,
  MicOff,
  Phone,
  PhoneOff,
  RotateCcw,
  Send,
  Sparkles,
  Volume2,
} from "lucide-react";
import { toast } from "sonner";
import type { Agent } from "@/lib/types";
import {
  createRuntimeSession,
  createConnectionTicket,
  endRuntimeSession,
  getVoiceReadiness,
  runtimeAudioSocketUrl,
  runtimeSocketUrl,
  sendRuntimeMessage,
  type RuntimeCitation,
  type RuntimeEvent,
  type VoiceReadiness,
} from "@/lib/runtime-client";
import {
  bufferedAudioMs,
  createPcmPlayer,
  STALE_AUDIO_BUFFER_MS,
  startMicrophone,
  type MicrophoneCapture,
  type PcmPlayer,
} from "@/lib/audio-client";
import { clearVoiceTimeline, recordVoiceEvent } from "@/lib/voice-timeline";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { AgentAvatar } from "@/components/common/agent-avatar";
import {
  Sheet,
  SheetContent,
  SheetTitle,
  SheetDescription,
} from "@/components/ui/sheet";

const bars = Array.from({ length: 42 }, (_, index) => {
  const wave = Math.sin(index * 0.7) * 0.5 + Math.cos(index * 0.31) * 0.5;
  return 18 + Math.abs(wave) * 54;
});

function engineLabel(provider: string): string {
  if (provider.startsWith("deepgram-aura")) return "Deepgram Aura";
  if (provider === "deepgram-flux") return "Deepgram Flux";
  if (provider.startsWith("deepgram-")) return `Deepgram ${provider.slice("deepgram-".length)}`;
  if (provider === "ffmpeg-whisper") return "local Whisper";
  if (provider === "ffmpeg-flite") return "local Flite";
  return provider;
}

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
  children,
}: {
  agent: Agent;
  children: React.ReactNode;
}) {
  const [open, setOpen] = React.useState(false);
  const [callState, setCallState] = React.useState<"idle" | "connecting" | "live" | "ended">(
    "idle"
  );
  const [transport, setTransport] = React.useState<"backend" | null>(null);
  const [sessionId, setSessionId] = React.useState<string | null>(null);
  const [seconds, setSeconds] = React.useState(0);
  const [muted, setMuted] = React.useState(false);
  const [staleAudio, setStaleAudio] = React.useState(false);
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
  } | null>(null);
  const [effectiveModel, setEffectiveModel] = React.useState(agent.llmModel);
  const [readinessIssue, setReadinessIssue] = React.useState<VoiceReadiness | null>(null);
  const socketRef = React.useRef<WebSocket | null>(null);
  const streamingRef = React.useRef("");
  const callTokenRef = React.useRef(0);
  const transcriptEndRef = React.useRef<HTMLDivElement | null>(null);
  const micRef = React.useRef<MicrophoneCapture | null>(null);
  const playerRef = React.useRef<PcmPlayer | null>(null);
  const mutedRef = React.useRef(false);
  const audioReadyRef = React.useRef(false);
  const hangupAfterAudioRef = React.useRef(false);
  // Only binary frames that belong to the current, non-interrupted reply may
  // play. ``audio.started`` opens the window; an interrupt or completion closes
  // it so a late packet from a stopped reply stays silent.
  const liveAudioRef = React.useRef(false);
  const stopSequenceRef = React.useRef(0);
  const pendingStopRef = React.useRef<string | null>(null);
  // The reply whose audio window is open, so playback acknowledgments carry the
  // exact playback id even if the interrupt/completion payload omits it.
  const activePlaybackRef = React.useRef<{
    id: string;
    turnId?: string;
    ackable: boolean;
  } | null>(null);
  const heardPlaybackRef = React.useRef<string | null>(null);

  React.useEffect(() => {
    if (callState !== "live") return;
    const interval = window.setInterval(() => setSeconds((value) => value + 1), 1000);
    return () => window.clearInterval(interval);
  }, [callState]);

  React.useEffect(() => {
    transcriptEndRef.current?.scrollIntoView({ block: "nearest" });
  }, [callState, messages, pendingReply]);

  React.useEffect(() => {
    return () => {
      callTokenRef.current += 1;
      socketRef.current?.close();
      socketRef.current = null;
      micRef.current?.stop();
      micRef.current = null;
      playerRef.current?.close();
      playerRef.current = null;
    };
  }, []);

  function closeSocket() {
    const socket = socketRef.current;
    socketRef.current = null;
    if (
      socket &&
      (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)
    ) {
      socket.close();
    }
  }

  function stopMicrophone() {
    if (micRef.current) recordVoiceEvent("microphone.stopped");
    micRef.current?.stop();
    micRef.current = null;
  }

  function stopAudio() {
    stopMicrophone();
    playerRef.current?.close();
    playerRef.current = null;
    mutedRef.current = false;
    hangupAfterAudioRef.current = false;
    liveAudioRef.current = false;
    activePlaybackRef.current = null;
    pendingStopRef.current = null;
    setSpeaking(false);
  }

  function toggleMute() {
    setMuted((value) => {
      const next = !value;
      mutedRef.current = next;
      return next;
    });
  }

  function stopPlayback() {
    // Stop the scheduled reply and tell the server to stop producing it, so a
    // packet already in flight cannot start playing again.
    recordVoiceEvent("stop.requested");
    liveAudioRef.current = false;
    playerRef.current?.stop();
    setSpeaking(false);
    const socket = socketRef.current;
    if (audioMode && socket?.readyState === WebSocket.OPEN && pendingStopRef.current === null) {
      const requestId = String(++stopSequenceRef.current);
      pendingStopRef.current = requestId;
      socket.send(JSON.stringify({ type: "interrupt", request_id: requestId }));
    }
  }

  function reset() {
    callTokenRef.current += 1;
    closeSocket();
    stopAudio();
    setCallState("idle");
    setTransport(null);
    setSessionId(null);
    setSeconds(0);
    setMuted(false);
    setMessage("");
    setMessages([]);
    setPendingReply(false);
    setStreamingText("");
    setSpeaking(false);
    streamingRef.current = "";
  }

  async function connectSocket(id: string, voice: boolean) {
    closeSocket();
    const callToken = callTokenRef.current;
    const { ticket, protocol } = await createConnectionTicket(id, voice);
    if (callTokenRef.current !== callToken) return;
    const socket = new WebSocket(
      voice ? runtimeAudioSocketUrl(id) : runtimeSocketUrl(id),
      [protocol, `ticket.${ticket}`]
    );
    socket.binaryType = "arraybuffer";
    socketRef.current = socket;

    function sendPlaybackAck(playbackId: string, status: "finished" | "cleared") {
      if (!voice || socketRef.current !== socket || socket.readyState !== WebSocket.OPEN) return;
      const stats = playerRef.current?.stats(playbackId);
      const playedMs = Math.max(0, Math.round(stats?.playedMs ?? 0));
      const ack: Record<string, unknown> = {
        type: "playback",
        playback_id: playbackId,
        status,
        played_ms: playedMs,
      };
      if (status === "cleared") ack.position_ms = playedMs;
      socket.send(JSON.stringify(ack));
      recordVoiceEvent("playback.ack", {
        playbackId,
        detail: { status, playedMs },
      });
    }

    socket.onopen = () => recordVoiceEvent("socket.opened", { detail: { voice } });

    function closeAfterPlayback() {
      const player = playerRef.current;
      const drained = player ? player.drained() : Promise.resolve();
      // A suspended AudioContext (for example a backgrounded tab) may never
      // fire ``onended``; bound the wait so the socket cannot stay open.
      const bounded = Promise.race([
        drained,
        new Promise<void>((resolve) => window.setTimeout(resolve, 15_000)),
      ]);
      void bounded.then(() => {
        if (socketRef.current === socket) closeSocket();
      });
    }

    socket.onmessage = (event: MessageEvent<string | ArrayBuffer>) => {
      if (socketRef.current !== socket) return;
      if (typeof event.data !== "string") {
        if (voice && liveAudioRef.current) {
          const active = activePlaybackRef.current;
          if (active && heardPlaybackRef.current !== active.id) {
            heardPlaybackRef.current = active.id;
            recordVoiceEvent("audio.first_binary", {
              playbackId: active.id,
              turnId: active.turnId,
            });
          }
          playerRef.current?.play(event.data);
        }
        return;
      }

      let payload: RuntimeEvent;
      try {
        payload = JSON.parse(event.data) as RuntimeEvent;
      } catch {
        return;
      }

      if (payload.type === "audio.ready") {
        audioReadyRef.current = true;
        liveAudioRef.current = false;
        activePlaybackRef.current = null;
        recordVoiceEvent("audio.ready", {
          detail: { sampleRate: payload.sample_rate },
        });
        setVoiceEngine({
          stt: payload.stt_provider,
          tts: payload.tts_provider,
        });
        setCallState("live");
        return;
      }
      if (payload.type === "assistant.started") {
        setPendingReply(true);
        setSpeaking(false);
        streamingRef.current = "";
        setStreamingText("");
      } else if (payload.type === "transcript.user") {
        setMessages((current) => [...current, { role: "user", text: payload.text }]);
      } else if (payload.type === "assistant.delta") {
        streamingRef.current += payload.text;
        setStreamingText(streamingRef.current);
      } else if (payload.type === "assistant.completed") {
        streamingRef.current = "";
        setStreamingText("");
        setPendingReply(false);
        setMessages((current) => [
          ...current,
          {
            role: "agent",
            text: payload.message.text,
            citations: payload.citations,
            tools: payload.tool_calls.map((call) => call.name),
          },
        ]);
        if (payload.session_status === "ended") {
          setCallState("ended");
          if (voice) {
            stopMicrophone();
            hangupAfterAudioRef.current = true;
          } else {
            closeSocket();
          }
        }
      } else if (payload.type === "audio.started") {
        // An old start can already be on the wire when the user presses Stop.
        if (pendingStopRef.current !== null) return;
        const rate = payload.sample_rate ?? 16000;
        playerRef.current?.setSampleRate(rate);
        setVoiceEngine((engine) => engine && { ...engine, sampleRate: rate });
        liveAudioRef.current = true;
        const playbackId = payload.playback_id ?? "unknown";
        playerRef.current?.beginReply(playbackId);
        heardPlaybackRef.current = null;
        activePlaybackRef.current = {
          id: playbackId,
          turnId: payload.turn_id,
          ackable: typeof payload.playback_id === "string",
        };
        recordVoiceEvent("audio.started", {
          playbackId,
          turnId: payload.turn_id,
        });
        setSpeaking(true);
      } else if (payload.type === "audio.interrupted") {
        liveAudioRef.current = false;
        if (payload.request_id === pendingStopRef.current) pendingStopRef.current = null;
        const active = activePlaybackRef.current;
        const playbackId =
          payload.playback_id ?? (active?.ackable ? active.id : null);
        playerRef.current?.stop();
        recordVoiceEvent("audio.interrupted", {
          playbackId: playbackId ?? undefined,
          turnId: payload.turn_id ?? active?.turnId,
          detail: { requestId: payload.request_id },
        });
        if (playbackId) sendPlaybackAck(playbackId, "cleared");
        activePlaybackRef.current = null;
        setSpeaking(false);
        setPendingReply(false);
        setStreamingText("");
        streamingRef.current = "";
      } else if (payload.type === "audio.completed") {
        liveAudioRef.current = false;
        const player = playerRef.current;
        player?.finish();
        const active = activePlaybackRef.current;
        const playbackId = payload.playback_id ?? (active?.ackable ? active.id : null);
        recordVoiceEvent("audio.completed", {
          playbackId: playbackId ?? undefined,
          turnId: payload.turn_id ?? active?.turnId,
        });
        if (active && active.id === playbackId) {
          if (player && playbackId) {
            void player.drained(playbackId).then((result) => {
              if (activePlaybackRef.current === active) {
                activePlaybackRef.current = null;
                setSpeaking(false);
              }
              sendPlaybackAck(playbackId, result);
            });
          } else {
            activePlaybackRef.current = null;
            setSpeaking(false);
          }
        } else {
          void (player ? player.drained() : Promise.resolve()).then(() =>
            setSpeaking(false)
          );
        }
        if (hangupAfterAudioRef.current) {
          hangupAfterAudioRef.current = false;
          closeAfterPlayback();
        }
      } else if (payload.type === "session.ended") {
        setCallState("ended");
        if (voice) {
          stopMicrophone();
          // The terminal reply's PCM is already ordered ahead of this event;
          // let the scheduled chunks finish before tearing down the socket.
          hangupAfterAudioRef.current = false;
          closeAfterPlayback();
        } else {
          closeSocket();
        }
      } else if (payload.type === "error") {
        setPendingReply(false);
        setStreamingText("");
        streamingRef.current = "";
        toast.error(payload.detail);
      }
    };

    socket.onclose = () => {
      if (socketRef.current !== socket) return;
      socketRef.current = null;
      pendingStopRef.current = null;
      audioReadyRef.current = false;
      if (voice) stopMicrophone();
      setSpeaking(false);
      setCallState((current) => current === "connecting" || current === "live" ? "ended" : current);
      void endRuntimeSession(id).catch(() => undefined);
    };
  }

  async function startCall() {
    const token = ++callTokenRef.current;
    let createdSession: string | null = null;
    clearVoiceTimeline();
    recordVoiceEvent("call.start", { detail: { audioMode } });
    setSeconds(0);
    setMessages([]);
    setPendingReply(false);
    setStreamingText("");
    streamingRef.current = "";
    setSessionId(null);
    setTransport(null);
    setSpeaking(false);
    setCallState("connecting");
    audioReadyRef.current = false;
    setStaleAudio(false);

    if (audioMode) {
      setReadinessIssue(null);
      try {
        const readiness = await getVoiceReadiness(agent.id);
        if (callTokenRef.current !== token) return;
        if (readiness.llm_model) setEffectiveModel(readiness.llm_model);
        if (!readiness.ready) {
          // Explain the actual missing prerequisite before asking for the
          // microphone, and never prompt for access on an unusable draft.
          setReadinessIssue(readiness);
          setCallState("idle");
          toast.error(readiness.detail ?? "This draft cannot start a voice preview yet.");
          return;
        }
      } catch (error) {
        if (callTokenRef.current !== token) return;
        setCallState("idle");
        toast.error(
          error instanceof Error ? error.message : "Could not check voice readiness."
        );
        return;
      }
      playerRef.current?.close();
      const player = createPcmPlayer();
      player.resume();
      playerRef.current = player;
      try {
        const microphone = await startMicrophone((chunk) => {
          if (!audioReadyRef.current) return;
          const socket = socketRef.current;
          if (socket?.readyState !== WebSocket.OPEN) return;
          // Backpressure: queued send bytes are audio the server has not
          // received yet. Past the budget, capture stops rather than delivering
          // stale speech. Muted silence shares the same budget because it uses
          // this same path.
          const bufferedMs = bufferedAudioMs(socket);
          if (bufferedMs > STALE_AUDIO_BUFFER_MS) {
            recordVoiceEvent("audio.stale", { detail: { bufferedMs } });
            setStaleAudio(true);
            stopMicrophone();
            return;
          }
          if (mutedRef.current) {
            // Keep the audio cadence while muted by sending silence in place of
            // the microphone samples, so the speech detector can still observe
            // the trailing silence it needs to finalize the last utterance.
            socket.send(new ArrayBuffer(chunk.byteLength));
            return;
          }
          socket.send(chunk);
        });
        if (callTokenRef.current !== token) {
          microphone.stop();
          return;
        }
        micRef.current = microphone;
        mutedRef.current = false;
        setMuted(false);
        recordVoiceEvent("microphone.started");
      } catch (error) {
        player.close();
        playerRef.current = null;
        setCallState("idle");
        toast.error(
          error instanceof Error
            ? error.message
            : "Microphone access is required for a voice preview."
        );
        return;
      }
    }

    try {
      const session = await createRuntimeSession({ agentId: agent.id });
      createdSession = session.id;
      if (callTokenRef.current !== token) {
        void endRuntimeSession(session.id).catch(() => undefined);
        stopAudio();
        return;
      }
      setTransport("backend");
      setSessionId(session.id);
      setMessages(
        session.transcript
          .filter((item) => item.role === "agent" || item.role === "user")
          .map((item) => ({ role: item.role as "agent" | "user", text: item.text }))
      );
      await connectSocket(session.id, audioMode);
      if (callTokenRef.current === token && !audioMode) setCallState("live");
    } catch (error) {
      if (createdSession) void endRuntimeSession(createdSession).catch(() => undefined);
      if (callTokenRef.current !== token) return;
      stopAudio();
      setCallState("idle");
      setTransport(null);
      toast.error("Could not start the runtime session.", {
        description:
          error instanceof Error ? error.message : "Check that the API is running and try again.",
      });
    }
  }

  function endCall() {
    callTokenRef.current += 1;
    setCallState("ended");
    setPendingReply(false);
    setStreamingText("");
    streamingRef.current = "";
    stopMicrophone();
    hangupAfterAudioRef.current = false;
    liveAudioRef.current = false;
    if (audioMode) playerRef.current?.stop();
    const active = activePlaybackRef.current;
    activePlaybackRef.current = null;
    const activeSocket = socketRef.current;
    if (
      active?.ackable &&
      audioMode &&
      activeSocket?.readyState === WebSocket.OPEN
    ) {
      const stats = playerRef.current?.stats(active.id);
      const playedMs = Math.max(0, Math.round(stats?.playedMs ?? 0));
      activeSocket.send(
        JSON.stringify({
          type: "playback",
          playback_id: active.id,
          status: "cleared",
          played_ms: playedMs,
          position_ms: playedMs,
        })
      );
      recordVoiceEvent("playback.ack", {
        playbackId: active.id,
        detail: { status: "cleared", playedMs },
      });
    }

    if (transport !== "backend" || !sessionId) return;
    const socket = socketRef.current;
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: "end", outcome: "Preview ended" }));
    } else {
      void endRuntimeSession(sessionId).catch(() => undefined);
    }
  }

  function reconnectAudio() {
    // A backlogged transport cannot be flushed, so replace the socket instead
    // of replaying delayed caller audio.
    recordVoiceEvent("audio.reconnect");
    setStaleAudio(false);
    reset();
    void startCall();
  }

  async function sendMessage() {
    if (!message.trim()) return;
    const text = message.trim();
    setMessage("");

    if (transport !== "backend" || !sessionId) {
      toast.error("This conversation is not connected to the runtime.");
      return;
    }

    const socket = socketRef.current;
    if (socket?.readyState === WebSocket.OPEN) {
      if (!audioMode) setMessages((current) => [...current, { role: "user", text }]);
      socket.send(JSON.stringify({ type: "user_message", text }));
      return;
    }

    setMessages((current) => [...current, { role: "user", text }]);
    setPendingReply(true);
    try {
      const reply = await sendRuntimeMessage(sessionId, text);
      setMessages((current) => [
        ...current,
        {
          role: "agent",
          text: reply.message.text,
          citations: reply.citations,
          tools: reply.tool_calls.map((call) => call.name),
        },
      ]);
      if (reply.session_status === "ended") setCallState("ended");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "The runtime did not answer.");
      setMessages((current) => [
        ...current,
        {
          role: "agent",
          text: "I couldn't reach the runtime just now. Please try that again.",
        },
      ]);
    } finally {
      setPendingReply(false);
    }
  }

  function formatTimer(value: number) {
    return `${Math.floor(value / 60)
      .toString()
      .padStart(2, "0")}:${(value % 60).toString().padStart(2, "0")}`;
  }

  const value = React.useMemo(
    () => ({ openPreview: () => setOpen(true), closePreview: () => setOpen(false) }),
    []
  );

  return (
    <previewContext.Provider value={value}>
      {children}
      <Sheet
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (!next) reset();
        }}
      >
        <SheetContent className="max-w-[460px]">
          <div className="flex h-full flex-col">
            <div className="flex items-start gap-3 border-b border-border px-5 py-4 pr-12">
              <AgentAvatar
                initials={agent.initials}
                color={agent.color}
                size="md"
                status={agent.status}
              />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <SheetTitle className="truncate text-sm font-semibold">
                    {agent.name}
                  </SheetTitle>
                  <Badge variant="purple">Preview</Badge>
                </div>
                <SheetDescription className="mt-0.5 flex items-center gap-1.5">
                  <span className="size-1.5 rounded-full bg-success" />
                  {agent.voiceName} · {effectiveModel}
                </SheetDescription>
              </div>
            </div>

            <div className="flex-1 overflow-y-auto px-5 py-6">
              {callState === "idle" ? (
                <div className="flex h-full flex-col items-center justify-center pb-10 text-center">
                  <div className="relative mb-5">
                    <div className="absolute inset-0 rounded-full bg-[#e7e5df] blur-xl" />
                    <div className="relative grid size-24 place-items-center rounded-full border border-border bg-[linear-gradient(145deg,#f7f5ef,#e9e5da)] shadow-[inset_0_1px_0_white,0_10px_30px_-14px_rgba(20,20,19,0.35)]">
                      <Mic className="size-8 text-foreground/70" />
                    </div>
                  </div>
                  <h3 className="text-base font-semibold tracking-[-0.02em]">Ready to chat</h3>
                  <p className="mt-1.5 max-w-[280px] text-xs leading-relaxed text-muted-foreground">
                    Start a preview call to try {agent.voiceName}&apos;s greeting, grounded
                    answers, and tool flow.
                  </p>
                  <div className="mt-4 flex items-center gap-0.5 rounded-full border border-border bg-surface p-0.5 text-[11px]">
                    <button
                      type="button"
                      onClick={() => setAudioMode(false)}
                      className={
                        audioMode
                          ? "rounded-full px-3 py-1 text-muted-foreground transition-colors hover:text-foreground"
                          : "rounded-full bg-foreground px-3 py-1 font-medium text-white"
                      }
                    >
                      Text
                    </button>
                    <button
                      type="button"
                      onClick={() => setAudioMode(true)}
                      className={
                        audioMode
                          ? "rounded-full bg-foreground px-3 py-1 font-medium text-white"
                          : "rounded-full px-3 py-1 text-muted-foreground transition-colors hover:text-foreground"
                      }
                    >
                      Voice
                    </button>
                  </div>
                  <Button variant="primary" className="mt-3" onClick={startCall}>
                    {audioMode ? <Mic className="size-3.5" /> : <Phone className="size-3.5" />}
                    {audioMode ? "Start voice call" : "Start conversation"}
                  </Button>
                  <p className="mt-4 max-w-[300px] text-[10px] text-subtle-foreground">
                    {audioMode
                      ? "Live voice preview · uses your assigned speech and LLM connections"
                      : "Live text preview · uses the assigned workspace LLM connection"}
                  </p>
                  {audioMode && readinessIssue ? (
                    <div
                      role="alert"
                      className="mt-3 max-w-[330px] rounded-lg border border-warning/25 bg-warning-soft px-3 py-2 text-[11px] leading-relaxed text-warning"
                    >
                      <span>{readinessIssue.detail}</span>{" "}
                      <Link href="/settings?section=providers" className="font-medium underline">
                        Open AI connections
                      </Link>
                    </div>
                  ) : null}
                </div>
              ) : (
                <div className="flex h-full flex-col">
                  <div className="rounded-xl border border-border bg-[linear-gradient(180deg,#fbfaf7,#f5f3ed)] px-4 py-5 text-center">
                    <div className="mb-3 flex items-center justify-center gap-2 text-[11px] font-medium text-muted-foreground">
                      {callState === "connecting" ? (
                        <>
                          <span className="size-1.5 animate-pulse rounded-full bg-warning" />
                          Connecting
                        </>
                      ) : callState === "live" ? (
                        <>
                          <span className="relative flex size-2">
                            <span className="absolute inline-flex size-full animate-ping rounded-full bg-success opacity-60" />
                            <span className="relative inline-flex size-2 rounded-full bg-success" />
                          </span>
                          Live
                        </>
                      ) : (
                        <>
                          <span className="size-1.5 rounded-full bg-muted-foreground" />
                          Call ended
                        </>
                      )}
                      <span className="font-mono text-[10px] text-subtle-foreground">
                        {formatTimer(seconds)}
                      </span>
                    </div>
                    <div className="flex h-16 items-center justify-center gap-[3px]">
                      {bars.map((height, index) => (
                        <span
                          key={index}
                          className={
                            callState === "live" || speaking
                              ? "w-[3px] animate-wave rounded-full bg-foreground/70"
                              : "w-[3px] rounded-full bg-foreground/15"
                          }
                          style={{
                            height: callState === "live" || speaking ? `${height}%` : "12%",
                            animationDelay: `${(index % 9) * 90}ms`,
                            animationDuration: `${900 + (index % 5) * 120}ms`,
                          }}
                        />
                      ))}
                    </div>
                    {staleAudio && callState === "live" ? (
                      <div className="mt-2 rounded-md border border-amber-500/40 bg-amber-500/10 px-2 py-1.5 text-left text-[11px] text-amber-700 dark:text-amber-300">
                        Audio fell behind, so capture stopped. Reconnect for a fresh transport.
                        <Button
                          variant="secondary"
                          size="sm"
                          className="mt-1.5"
                          onClick={reconnectAudio}
                        >
                          <RotateCcw className="size-3.5" /> Reconnect audio
                        </Button>
                      </div>
                    ) : null}
                    {callState === "ended" ? (
                      <Button variant="secondary" size="sm" className="mt-2" onClick={reset}>
                        <RotateCcw className="size-3.5" /> Start over
                      </Button>
                    ) : (
                      <div className="mt-2 flex items-center justify-center gap-2">
                        <Button
                          variant="secondary"
                          size="icon-sm"
                          onClick={toggleMute}
                          disabled={!audioMode}
                          aria-label={muted ? "Unmute microphone" : "Mute microphone"}
                          title={
                            audioMode
                              ? muted
                                ? "Unmute microphone"
                                : "Mute microphone"
                              : "Microphone is used in voice mode"
                          }
                        >
                          {muted ? <MicOff className="size-3.5" /> : <Mic className="size-3.5" />}
                        </Button>
                        <Button
                          variant="secondary"
                          size="icon-sm"
                          onClick={stopPlayback}
                          disabled={!audioMode}
                          aria-label="Stop playback"
                          title="Stop playback"
                        >
                          <Volume2 className="size-3.5" />
                        </Button>
                        <Button
                          variant="danger"
                          size="icon-sm"
                          onClick={endCall}
                          aria-label="End call"
                        >
                          <PhoneOff className="size-3.5" />
                        </Button>
                      </div>
                    )}
                  </div>

                  <div className="mt-5 flex-1 space-y-3 overflow-y-auto">
                    {callState === "connecting" ? (
                      <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
                        <span className="flex gap-1">
                          <span className="size-1 animate-bounce rounded-full bg-muted-foreground [animation-delay:0ms]" />
                          <span className="size-1 animate-bounce rounded-full bg-muted-foreground [animation-delay:120ms]" />
                          <span className="size-1 animate-bounce rounded-full bg-muted-foreground [animation-delay:240ms]" />
                        </span>
                        Warming up the runtime...
                      </div>
                    ) : null}
                    {messages.map((item, index) => {
                      const sources = item.citations
                        ?.map((citation) => citation.document_name)
                        .filter((name, sourceIndex, all) => all.indexOf(name) === sourceIndex);
                      return (
                        <div
                          key={`${item.role}-${index}`}
                          className={
                            item.role === "agent"
                              ? "flex items-start gap-2.5"
                              : "flex flex-row-reverse items-start gap-2.5"
                          }
                        >
                          {item.role === "agent" ? (
                            <AgentAvatar
                              initials={agent.initials}
                              color={agent.color}
                              size="sm"
                            />
                          ) : (
                            <span className="grid size-7 shrink-0 place-items-center rounded-full bg-surface-strong text-[10px] font-medium">
                              You
                            </span>
                          )}
                          <div
                            className={
                              item.role === "agent"
                                ? "max-w-[290px] rounded-xl rounded-tl-sm border border-border bg-surface px-3 py-2 text-xs leading-relaxed"
                                : "max-w-[290px] rounded-xl rounded-tr-sm bg-foreground px-3 py-2 text-xs leading-relaxed text-white"
                            }
                          >
                            <div>{item.text}</div>
                            {sources?.length || item.tools?.length ? (
                              <div className="mt-2 flex flex-wrap gap-1 border-t border-border/60 pt-1.5">
                                {sources?.map((name) => (
                                  <span
                                    key={name}
                                    className="max-w-full truncate rounded bg-surface-subtle px-1.5 py-0.5 text-[9px] text-muted-foreground"
                                  >
                                    {name}
                                  </span>
                                ))}
                                {item.tools?.map((name) => (
                                  <span
                                    key={name}
                                    className="rounded bg-[#f3eefc] px-1.5 py-0.5 text-[9px] text-[#7c3aed]"
                                  >
                                    tool · {name}
                                  </span>
                                ))}
                              </div>
                            ) : null}
                          </div>
                        </div>
                      );
                    })}
                    {pendingReply ? (
                      <div className="flex items-start gap-2.5">
                        <AgentAvatar
                          initials={agent.initials}
                          color={agent.color}
                          size="sm"
                        />
                        <div className="max-w-[290px] rounded-xl rounded-tl-sm border border-border bg-surface px-3 py-2 text-xs leading-relaxed">
                          {streamingText ? (
                            <>
                              {streamingText}
                              <span className="ml-0.5 inline-block h-3 w-1 animate-pulse bg-foreground/40 align-middle" />
                            </>
                          ) : (
                            <span className="flex gap-1 py-0.5">
                              <span className="size-1 animate-bounce rounded-full bg-muted-foreground [animation-delay:0ms]" />
                              <span className="size-1 animate-bounce rounded-full bg-muted-foreground [animation-delay:120ms]" />
                              <span className="size-1 animate-bounce rounded-full bg-muted-foreground [animation-delay:240ms]" />
                            </span>
                          )}
                        </div>
                      </div>
                    ) : null}
                    <div ref={transcriptEndRef} />
                  </div>

                  {callState === "live" ? (
                    <div className="mt-4 flex items-center gap-2 rounded-lg border border-border bg-surface p-1.5">
                      <input
                        value={message}
                        onChange={(event) => setMessage(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") sendMessage();
                        }}
                        placeholder={pendingReply ? "Waiting for the agent..." : "Or type a message..."}
                        disabled={pendingReply}
                        className="min-w-0 flex-1 bg-transparent px-2 text-xs outline-none placeholder:text-subtle-foreground disabled:opacity-60"
                      />
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        onClick={sendMessage}
                        disabled={pendingReply}
                      >
                        <Send className="size-3.5" />
                      </Button>
                    </div>
                  ) : null}
                </div>
              )}
            </div>

            <div className="flex items-center gap-2 border-t border-border bg-surface-subtle px-5 py-3 text-[10px] text-muted-foreground">
              <Sparkles className="size-3 text-[#8b5cf6]" />
              {transport === "backend"
                ? audioMode
                  ? voiceEngine
                    ? `Voice preview — ${engineLabel(voiceEngine.stt)} listening, ${engineLabel(
                        voiceEngine.tts
                      )} speaking${voiceEngine.sampleRate ? ` at ${voiceEngine.sampleRate / 1000} kHz` : ""}.`
                    : "Voice preview — connecting to the speech engine."
                  : "Connected to the OneOne runtime — grounded answers, citations, and tool calls. Switch to Voice for the audio pipeline."
                : "Start a preview to connect to OneOne. Assign LLM and speech providers in Settings → AI connections."}
              <AudioLines className="ml-auto size-3.5" />
            </div>
          </div>
        </SheetContent>
      </Sheet>
    </previewContext.Provider>
  );
}
