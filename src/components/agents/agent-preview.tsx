"use client";

import * as React from "react";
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
  endRuntimeSession,
  runtimeAudioSocketUrl,
  runtimeSocketUrl,
  sendRuntimeMessage,
  type RuntimeCitation,
  type RuntimeEvent,
} from "@/lib/runtime-client";
import {
  createPcmPlayer,
  startMicrophone,
  type MicrophoneCapture,
  type PcmPlayer,
} from "@/lib/audio-client";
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

const demoLines = [
  { at: 1, role: "agent", text: "Thanks for calling Innl's Boutique Hotel. I'm Aria. How can I help you today?" },
  { at: 4, role: "user", text: "Hi, do you have a king room available this weekend?" },
  { at: 8, role: "agent", text: "Let me check. We have a king room for Friday and Saturday at $289 a night. Would you like me to hold it?" },
  { at: 13, role: "user", text: "Yes, that would be great." },
  { at: 16, role: "agent", text: "Perfect. I just need your name and email, and I'll send the confirmation right away." },
];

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
  const [transport, setTransport] = React.useState<"backend" | "mock" | null>(null);
  const [sessionId, setSessionId] = React.useState<string | null>(null);
  const [seconds, setSeconds] = React.useState(0);
  const [muted, setMuted] = React.useState(false);
  const [message, setMessage] = React.useState("");
  const [messages, setMessages] = React.useState<PreviewMessage[]>([]);
  const [pendingReply, setPendingReply] = React.useState(false);
  const [streamingText, setStreamingText] = React.useState("");
  const [audioMode, setAudioMode] = React.useState(false);
  const [speaking, setSpeaking] = React.useState(false);
  const socketRef = React.useRef<WebSocket | null>(null);
  const streamingRef = React.useRef("");
  const callTokenRef = React.useRef(0);
  const transcriptEndRef = React.useRef<HTMLDivElement | null>(null);
  const micRef = React.useRef<MicrophoneCapture | null>(null);
  const playerRef = React.useRef<PcmPlayer | null>(null);
  const mutedRef = React.useRef(false);
  const hangupAfterAudioRef = React.useRef(false);

  React.useEffect(() => {
    if (callState !== "live") return;
    const interval = window.setInterval(() => setSeconds((value) => value + 1), 1000);
    return () => window.clearInterval(interval);
  }, [callState]);

  React.useEffect(() => {
    if (callState !== "connecting" || transport !== "mock") return;
    const timeout = window.setTimeout(() => setCallState("live"), 900);
    return () => window.clearTimeout(timeout);
  }, [callState, transport]);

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
    micRef.current?.stop();
    micRef.current = null;
  }

  function stopAudio() {
    stopMicrophone();
    playerRef.current?.close();
    playerRef.current = null;
    mutedRef.current = false;
    hangupAfterAudioRef.current = false;
    setSpeaking(false);
  }

  function toggleMute() {
    setMuted((value) => {
      const next = !value;
      mutedRef.current = next;
      return next;
    });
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

  function connectSocket(id: string, voice: boolean) {
    closeSocket();
    const socket = new WebSocket(
      voice ? runtimeAudioSocketUrl(id) : runtimeSocketUrl(id)
    );
    socket.binaryType = "arraybuffer";
    socketRef.current = socket;

    socket.onmessage = (event: MessageEvent<string | ArrayBuffer>) => {
      if (typeof event.data !== "string") {
        if (voice) playerRef.current?.play(event.data);
        return;
      }

      let payload: RuntimeEvent;
      try {
        payload = JSON.parse(event.data) as RuntimeEvent;
      } catch {
        return;
      }

      if (payload.type === "audio.ready") {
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
        setSpeaking(true);
      } else if (payload.type === "audio.completed") {
        setSpeaking(false);
        if (hangupAfterAudioRef.current) {
          hangupAfterAudioRef.current = false;
          closeSocket();
        }
      } else if (payload.type === "session.ended") {
        setCallState("ended");
        if (voice) {
          stopMicrophone();
          hangupAfterAudioRef.current = true;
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
      if (socketRef.current === socket) socketRef.current = null;
      if (voice) stopMicrophone();
      setSpeaking(false);
    };
  }

  async function startCall() {
    const token = ++callTokenRef.current;
    setSeconds(0);
    setMessages([]);
    setPendingReply(false);
    setStreamingText("");
    streamingRef.current = "";
    setSessionId(null);
    setTransport(null);
    setSpeaking(false);
    setCallState("connecting");

    if (audioMode) {
      playerRef.current?.close();
      const player = createPcmPlayer(16000);
      player.resume();
      playerRef.current = player;
      try {
        const microphone = await startMicrophone((chunk) => {
          if (mutedRef.current) return;
          const socket = socketRef.current;
          if (socket?.readyState === WebSocket.OPEN) socket.send(chunk);
        });
        if (callTokenRef.current !== token) {
          microphone.stop();
          return;
        }
        micRef.current = microphone;
        mutedRef.current = false;
        setMuted(false);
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
      connectSocket(session.id, audioMode);
      if (!audioMode) setCallState("live");
    } catch {
      if (callTokenRef.current !== token) return;
      stopAudio();
      setTransport("mock");
      toast.info("Runtime API unavailable — using the built-in preview demo.");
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
    if (audioMode) playerRef.current?.stop();

    if (transport !== "backend" || !sessionId) return;
    const socket = socketRef.current;
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: "end", outcome: "Preview ended" }));
    } else {
      void endRuntimeSession(sessionId).catch(() => undefined);
    }
  }

  async function sendMessage() {
    if (!message.trim()) return;
    const text = message.trim();
    setMessage("");

    if (transport === "backend" && sessionId) {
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
      return;
    }

    setMessages((current) => [...current, { role: "user", text }]);
    window.setTimeout(() => {
      setMessages((current) => [
        ...current,
        {
          role: "agent",
          text: "The backend runtime isn't reachable right now, so this is a demo reply. Start the API on port 8000 for grounded answers, citations, and tool calls.",
        },
      ]);
    }, 700);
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

  const visibleLines = transport === "mock" ? demoLines.filter((line) => seconds >= line.at) : [];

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
                  {agent.voiceName} · {agent.llmModel}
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
                      ? "Live voice preview · microphone → Whisper STT → Pipecat → Flite TTS"
                      : "Live text preview · connects to the local FastAPI runtime"}
                  </p>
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
                          onClick={() => playerRef.current?.stop()}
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
                    {visibleLines.map((line) => (
                      <div
                        key={`${line.at}-${line.role}`}
                        className={
                          line.role === "agent"
                            ? "flex items-start gap-2.5"
                            : "flex flex-row-reverse items-start gap-2.5"
                        }
                      >
                        {line.role === "agent" ? (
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
                            line.role === "agent"
                              ? "max-w-[290px] rounded-xl rounded-tl-sm border border-border bg-surface px-3 py-2 text-xs leading-relaxed"
                              : "max-w-[290px] rounded-xl rounded-tr-sm bg-foreground px-3 py-2 text-xs leading-relaxed text-white"
                          }
                        >
                          {line.text}
                        </div>
                      </div>
                    ))}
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
                  ? "Voice preview — local Whisper STT, Pipecat pipeline, and Flite TTS."
                  : "Connected to the OneOne runtime — grounded answers, citations, and tool calls. Switch to Voice for the audio pipeline."
                : transport === "mock"
                  ? "Runtime API unavailable — showing the built-in demo. Start the backend on port 8000 to go live."
                  : "Start a preview to connect to the OneOne runtime. Voice uses the local Pipecat audio pipeline."}
              <AudioLines className="ml-auto size-3.5" />
            </div>
          </div>
        </SheetContent>
      </Sheet>
    </previewContext.Provider>
  );
}
