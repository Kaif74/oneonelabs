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
import type { Agent } from "@/lib/types";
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
  const [seconds, setSeconds] = React.useState(0);
  const [muted, setMuted] = React.useState(false);
  const [message, setMessage] = React.useState("");
  const [messages, setMessages] = React.useState<{ role: "user" | "agent"; text: string }[]>([]);

  React.useEffect(() => {
    if (callState !== "live") return;
    const interval = window.setInterval(() => setSeconds((value) => value + 1), 1000);
    return () => window.clearInterval(interval);
  }, [callState]);

  React.useEffect(() => {
    if (callState !== "connecting") return;
    const timeout = window.setTimeout(() => setCallState("live"), 900);
    return () => window.clearTimeout(timeout);
  }, [callState]);

  function reset() {
    setCallState("idle");
    setSeconds(0);
    setMuted(false);
    setMessages([]);
  }

  function startCall() {
    setSeconds(0);
    setMessages([]);
    setCallState("connecting");
  }

  function endCall() {
    setCallState("ended");
  }

  function sendMessage() {
    if (!message.trim()) return;
    const text = message.trim();
    setMessage("");
    setMessages((current) => [...current, { role: "user", text }]);
    window.setTimeout(() => {
      setMessages((current) => [
        ...current,
        {
          role: "agent",
          text: "I can help with that. In the live runtime this message goes through the Pipecat pipeline and comes back with synthesized speech.",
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

  const visibleLines = demoLines.filter((line) => seconds >= line.at);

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
                    Start a mock web call to try {agent.voiceName}&apos;s greeting, turn-taking,
                    and tool flow.
                  </p>
                  <Button variant="primary" className="mt-5" onClick={startCall}>
                    <Phone className="size-3.5" /> Start conversation
                  </Button>
                  <p className="mt-4 text-[10px] text-subtle-foreground">
                    Mock preview · Pipecat transport connects in the backend milestone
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
                        Warming up the voice pipeline...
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
                    {messages.map((item, index) => (
                      <div
                        key={`${item.role}-${index}`}
                        className={
                          item.role === "agent"
                            ? "flex items-start gap-2.5"
                            : "flex flex-row-reverse items-start gap-2.5"
                        }
                      >
                        <div
                          className={
                            item.role === "agent"
                              ? "max-w-[290px] rounded-xl rounded-tl-sm border border-border bg-surface px-3 py-2 text-xs leading-relaxed"
                              : "max-w-[290px] rounded-xl rounded-tr-sm bg-foreground px-3 py-2 text-xs leading-relaxed text-white"
                          }
                        >
                          {item.text}
                        </div>
                      </div>
                    ))}
                  </div>

                  {callState === "live" ? (
                    <div className="mt-4 flex items-center gap-2 rounded-lg border border-border bg-surface p-1.5">
                      <input
                        value={message}
                        onChange={(event) => setMessage(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") sendMessage();
                        }}
                        placeholder="Or type a message..."
                        className="min-w-0 flex-1 bg-transparent px-2 text-xs outline-none placeholder:text-subtle-foreground"
                      />
                      <Button variant="ghost" size="icon-sm" onClick={sendMessage}>
                        <Send className="size-3.5" />
                      </Button>
                    </div>
                  ) : null}
                </div>
              )}
            </div>

            <div className="flex items-center gap-2 border-t border-border bg-surface-subtle px-5 py-3 text-[10px] text-muted-foreground">
              <Sparkles className="size-3 text-[#8b5cf6]" />
              The preview is a UI mock. Live audio will stream through Pipecat over WebRTC.
              <AudioLines className="ml-auto size-3.5" />
            </div>
          </div>
        </SheetContent>
      </Sheet>
    </previewContext.Provider>
  );
}
