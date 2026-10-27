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
  runtimeSocketUrl,
  sendRuntimeMessage,
  type RuntimeCitation,
  type RuntimeEvent,
} from "@/lib/runtime-client";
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
  const socketRef = React.useRef<WebSocket | null>(null);
  const streamingRef = React.useRef("");
  const callTokenRef = React.useRef(0);
  const transcriptEndRef = React.useRef<HTMLDivElement | null>(null);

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

  function reset() {
    callTokenRef.current += 1;
    closeSocket();
    setCallState("idle");
    setTransport(null);
    setSessionId(null);
    setSeconds(0);
    setMuted(false);
    setMessage("");
    setMessages([]);
    setPendingReply(false);
    setStreamingText("");
    streamingRef.current = "";
  }

  function connectSocket(id: string) {
    closeSocket();
    const socket = new WebSocket(runtimeSocketUrl(id));
    socketRef.current = socket;

    socket.onmessage = (event: MessageEvent<string>) => {
      let payload: RuntimeEvent;
      try {
        payload = JSON.parse(event.data) as RuntimeEvent;
      } catch {
        return;
      }

      if (payload.type === "assistant.started") {
        setPendingReply(true);
        streamingRef.current = "";
        setStreamingText("");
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
          closeSocket();
        }
      } else if (payload.type === "session.ended") {
        setCallState("ended");
        closeSocket();
      } else if (payload.type === "error") {
        setPendingReply(false);
        setStreamingText("");
        streamingRef.current = "";
        toast.error(payload.detail);
      }
    };

    socket.onclose = () => {
      if (socketRef.current === socket) socketRef.current = null;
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
    setCallState("connecting");

    try {
      const session = await createRuntimeSession({ agentId: agent.id });
      if (callTokenRef.current !== token) {
        void endRuntimeSession(session.id).catch(() => undefined);
        return;
      }
      setTransport("backend");
      setSessionId(session.id);
      setMessages(
        session.transcript
          .filter((item) => item.role === "agent" || item.role === "user")
          .map((item) => ({ role: item.role as "agent" | "user", text: item.text }))
      );
      connectSocket(session.id);
      setCallState("live");
    } catch {
      if (callTokenRef.current !== token) return;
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
    setMessages((current) => [...current, { role: "user", text }]);

    if (transport === "backend" && sessionId) {
      const socket = socketRef.current;
      if (socket?.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: "user_message", text }));
        return;
      }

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
                  <Button variant="primary" className="mt-5" onClick={startCall}>
                    <Phone className="size-3.5" /> Start conversation
                  </Button>
                  <p className="mt-4 text-[10px] text-subtle-foreground">
                    Live text preview · connects to the local FastAPI runtime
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
                            callState === "live"
                              ? "w-[3px] animate-wave rounded-full bg-foreground/70"
                              : "w-[3px] rounded-full bg-foreground/15"
                          }
                          style={{
                            height: callState === "live" ? `${height}%` : "12%",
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
                          onClick={() => setMuted((value) => !value)}
                          aria-label={muted ? "Unmute" : "Mute"}
                        >
                          {muted ? <MicOff className="size-3.5" /> : <Mic className="size-3.5" />}
                        </Button>
                        <Button variant="secondary" size="icon-sm" aria-label="Speaker">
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
                ? "Connected to the OneOne runtime — grounded answers, citations, and tool calls. Audio via Pipecat is next."
                : transport === "mock"
                  ? "Runtime API unavailable — showing the built-in demo. Start the backend on port 8000 to go live."
                  : "Start a preview to connect to the OneOne runtime. Audio via Pipecat is next."}
              <AudioLines className="ml-auto size-3.5" />
            </div>
          </div>
        </SheetContent>
      </Sheet>
    </previewContext.Provider>
  );
}
