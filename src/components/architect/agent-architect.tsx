"use client";

import * as React from "react";
import {
  ArrowRight,
  BookOpen,
  Bot,
  Check,
  GitBranch,
  Send,
  Sparkles,
  User,
  AudioLines,
  Wand2,
  Wrench,
} from "lucide-react";
import { toast } from "sonner";
import type { Agent } from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { AgentAvatar } from "@/components/common/agent-avatar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/input";
import { cn } from "@/lib/utils";

type Message = {
  id: string;
  role: "assistant" | "user";
  content: string;
  bullets?: string[];
};

const initialMessages: Message[] = [
  {
    id: "m1",
    role: "assistant",
    content:
      "I can update this agent end to end: prompt, voice, tools, knowledge, procedures, and workflow. Tell me the outcome you want and I'll draft the configuration.",
    bullets: [
      "Refine tone or add hard constraints",
      "Attach a new tool or knowledge source",
      "Add a procedure and wire a workflow branch",
    ],
  },
  {
    id: "m2",
    role: "user",
    content:
      "Make the agent a little warmer, add a late-checkout procedure, and always ask for the guest's email before checking availability.",
  },
  {
    id: "m3",
    role: "assistant",
    content:
      "Done. I've drafted three changes and left the current production version untouched. Review the proposal on the right.",
    bullets: [
      "Adjusted the system prompt tone and added an empathy instruction for delays",
      "Added a Late checkout procedure with an $45 fee and 2 PM cutoff",
      "Moved email collection before check_availability and updated the confirmation copy",
    ],
  },
];

const suggestions = [
  "Make the agent more concise",
  "Add a group booking flow",
  "Escalate billing disputes faster",
];

const proposal = [
  { icon: Bot, label: "Prompt", value: "Warmer tone + confirmation step", tone: "bg-[#f5f4f0] text-[#3f3f3a]" },
  { icon: AudioLines, label: "Voice", value: "Aria · pace slightly slower", tone: "bg-[#fdf6e9] text-[#8a6114]" },
  { icon: Wrench, label: "Tools", value: "No changes", tone: "bg-[#eef3ff] text-[#2d5bb8]" },
  { icon: BookOpen, label: "Knowledge", value: "Late checkout policy added", tone: "bg-[#f4eeff] text-[#6d3fc0]" },
  { icon: GitBranch, label: "Workflow", value: "New late-checkout branch", tone: "bg-[#eef7ef] text-[#237a43]" },
];

export function AgentArchitect({ agent }: { agent: Agent }) {
  const [messages, setMessages] = React.useState(initialMessages);
  const [input, setInput] = React.useState("");
  const [thinking, setThinking] = React.useState(false);
  const [applied, setApplied] = React.useState(false);
  const scrollRef = React.useRef<HTMLDivElement>(null);

  React.useEffect(() => {
    scrollRef.current?.scrollTo({
      top: scrollRef.current.scrollHeight,
      behavior: "smooth",
    });
  }, [messages, thinking]);

  React.useEffect(() => {
    const saved = window.sessionStorage.getItem("oneone.architect.prompt");
    if (!saved) return;
    window.sessionStorage.removeItem("oneone.architect.prompt");
    setMessages((current) => [
      ...current,
      { id: "carried-prompt", role: "user", content: saved },
      {
        id: "carried-response",
        role: "assistant",
        content:
          "I've drafted a proposal for that brief. Review the configuration on the right, then apply it to the draft when it looks right.",
        bullets: [
          "Selected a voice and model that fit the brief",
          "Added the tools and knowledge needed for the core flow",
          "Queued guardrail checks and test cases",
        ],
      },
    ]);
  }, []);

  function submit(text: string) {
    const trimmed = text.trim();
    if (!trimmed || thinking) return;
    setMessages((current) => [
      ...current,
      { id: `user-${Date.now()}`, role: "user", content: trimmed },
    ]);
    setInput("");
    setThinking(true);
    window.setTimeout(() => {
      setMessages((current) => [
        ...current,
        {
          id: `assistant-${Date.now()}`,
          role: "assistant",
          content:
            "I've updated the proposal. The new branch and prompt changes are ready to review. Nothing is live until you apply and publish.",
          bullets: [
            "Added the requested behavior without breaking existing guardrails",
            "Kept the fallback transfer path intact",
            "Queued 2 new test cases for the change",
          ],
        },
      ]);
      setThinking(false);
      setApplied(false);
    }, 1100);
  }

  return (
    <PageShell>
      <PageHeader
        title={
          <span className="flex items-center gap-2">
            Architect <Badge variant="warning">Alpha</Badge>
          </span>
        }
        description={`Describe changes to ${agent.name} in plain language. Review the proposal before anything reaches production.`}
        actions={
          <Button
            variant="secondary"
            size="sm"
            onClick={() => {
              setMessages(initialMessages);
              setApplied(false);
              toast("Conversation reset");
            }}
          >
            Reset
          </Button>
        }
      />

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_390px]">
        <Card className="flex h-[calc(100dvh-13.5rem)] min-h-[620px] flex-col overflow-hidden">
          <div className="flex items-center gap-2.5 border-b border-border px-4 py-3">
            <span className="grid size-8 place-items-center rounded-lg bg-[linear-gradient(145deg,#f4eeff,#e5d9ff)] text-[#6d3fc0]">
              <Wand2 className="size-4" />
            </span>
            <div className="min-w-0 flex-1">
              <div className="text-xs font-semibold">Build with Architect</div>
              <div className="text-[10px] text-muted-foreground">
                Context: {agent.name} · v11 live
              </div>
            </div>
            <Badge variant="purple">Proposal mode</Badge>
          </div>

          <div ref={scrollRef} className="flex-1 overflow-y-auto px-4 py-5">
            <div className="mx-auto max-w-2xl space-y-5">
              {messages.map((message) => (
                <div
                  key={message.id}
                  className={cn(
                    "flex items-start gap-2.5",
                    message.role === "user" && "flex-row-reverse"
                  )}
                >
                  {message.role === "assistant" ? (
                    <span className="grid size-7 shrink-0 place-items-center rounded-lg bg-[linear-gradient(145deg,#f4eeff,#e5d9ff)] text-[#6d3fc0]">
                      <Sparkles className="size-3.5" />
                    </span>
                  ) : (
                    <span className="grid size-7 shrink-0 place-items-center rounded-full bg-surface-strong text-[9px] font-semibold text-muted-foreground">
                      <User className="size-3.5" />
                    </span>
                  )}
                  <div
                    className={cn(
                      "max-w-[85%] rounded-xl px-3.5 py-2.5 text-xs leading-relaxed",
                      message.role === "assistant"
                        ? "border border-border bg-surface"
                        : "bg-foreground text-white"
                    )}
                  >
                    <p>{message.content}</p>
                    {message.bullets ? (
                      <ul className="mt-2 space-y-1">
                        {message.bullets.map((bullet) => (
                          <li key={bullet} className="flex items-start gap-1.5">
                            <Check
                              className={cn(
                                "mt-0.5 size-3 shrink-0",
                                message.role === "assistant" ? "text-success" : "text-white/70"
                              )}
                            />
                            <span
                              className={
                                message.role === "assistant"
                                  ? "text-[11px] text-muted-foreground"
                                  : "text-[11px] text-white/85"
                              }
                            >
                              {bullet}
                            </span>
                          </li>
                        ))}
                      </ul>
                    ) : null}
                  </div>
                </div>
              ))}
              {thinking ? (
                <div className="flex items-start gap-2.5">
                  <span className="grid size-7 shrink-0 place-items-center rounded-lg bg-[linear-gradient(145deg,#f4eeff,#e5d9ff)] text-[#6d3fc0]">
                    <Sparkles className="size-3.5 animate-pulse" />
                  </span>
                  <div className="flex items-center gap-1.5 rounded-xl border border-border bg-surface px-3 py-2.5">
                    <span className="size-1 animate-bounce rounded-full bg-muted-foreground [animation-delay:0ms]" />
                    <span className="size-1 animate-bounce rounded-full bg-muted-foreground [animation-delay:120ms]" />
                    <span className="size-1 animate-bounce rounded-full bg-muted-foreground [animation-delay:240ms]" />
                    <span className="ml-1 text-[10px] text-muted-foreground">
                      Architect is drafting...
                    </span>
                  </div>
                </div>
              ) : null}
            </div>
          </div>

          <div className="border-t border-border bg-surface-subtle/60 p-3">
            <div className="mx-auto max-w-2xl">
              <div className="mb-2 flex flex-wrap gap-1.5">
                {suggestions.map((suggestion) => (
                  <button
                    key={suggestion}
                    type="button"
                    onClick={() => submit(suggestion)}
                    className="rounded-full border border-border bg-surface px-2.5 py-1 text-[10px] text-muted-foreground transition hover:border-border-strong hover:text-foreground"
                  >
                    {suggestion}
                  </button>
                ))}
              </div>
              <div className="flex items-end gap-2 rounded-xl border border-border bg-surface p-1.5 shadow-sm focus-within:border-border-strong">
                <Textarea
                  value={input}
                  onChange={(event) => setInput(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" && !event.shiftKey) {
                      event.preventDefault();
                      submit(input);
                    }
                  }}
                  placeholder="Describe a change..."
                  className="min-h-9 resize-none border-0 px-2 py-2 text-xs shadow-none focus:ring-0"
                  rows={1}
                />
                <Button
                  variant="primary"
                  size="icon-sm"
                  onClick={() => submit(input)}
                  disabled={!input.trim() || thinking}
                  aria-label="Send"
                >
                  <Send className="size-3.5" />
                </Button>
              </div>
              <p className="mt-1.5 text-center text-[9px] text-subtle-foreground">
                Architect proposes changes. You review and apply them.
              </p>
            </div>
          </div>
        </Card>

        <div className="space-y-5">
          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>Proposed configuration</CardTitle>
                <CardDescription>Review before applying to the draft.</CardDescription>
              </div>
              <Badge variant="warning" dot>
                Draft
              </Badge>
            </CardHeader>
            <CardContent className="space-y-2">
              <div className="mb-3 flex items-center gap-2.5 rounded-lg border border-border bg-surface-subtle p-2.5">
                <AgentAvatar
                  initials={agent.initials}
                  color={agent.color}
                  size="md"
                  status={agent.status}
                />
                <div className="min-w-0">
                  <div className="truncate text-xs font-medium">{agent.name}</div>
                  <div className="text-[10px] text-muted-foreground">
                    {agent.voiceName} · {agent.llmModel}
                  </div>
                </div>
              </div>
              {proposal.map((item) => {
                const Icon = item.icon;
                return (
                  <div key={item.label} className="flex items-center gap-2.5 py-1.5">
                    <span className={cn("grid size-7 shrink-0 place-items-center rounded-md", item.tone)}>
                      <Icon className="size-3.5" />
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="text-[10px] font-medium">{item.label}</div>
                      <div className="truncate text-[10px] text-muted-foreground">{item.value}</div>
                    </div>
                    <Check className="size-3 text-success" />
                  </div>
                );
              })}
              <div className="flex gap-2 border-t border-border pt-3">
                <Button
                  variant="primary"
                  size="sm"
                  className="flex-1"
                  onClick={() => {
                    setApplied(true);
                    toast.success("Proposal applied to draft", {
                      description: "Review the diff in Agent settings, then publish when ready.",
                    });
                  }}
                >
                  {applied ? (
                    <>
                      <Check className="size-3.5" /> Applied
                    </>
                  ) : (
                    <>
                      Apply changes <ArrowRight className="size-3.5" />
                    </>
                  )}
                </Button>
                <Button variant="ghost" size="sm" onClick={() => toast("Proposal discarded")}>
                  Discard
                </Button>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2">
              <div>
                <CardTitle>Guardrail checks</CardTitle>
                <CardDescription>Architect validates before proposing.</CardDescription>
              </div>
            </CardHeader>
            <CardContent className="space-y-2">
              {[
                "System prompt stays within policy",
                "Tool schemas remain valid",
                "No new PII exposure",
                "Fallback transfer path intact",
              ].map((check) => (
                <div key={check} className="flex items-center gap-2 text-[10px] text-muted-foreground">
                  <Check className="size-3 text-success" /> {check}
                </div>
              ))}
            </CardContent>
          </Card>

          <div className="rounded-xl border border-border bg-[linear-gradient(145deg,#fcfbf7,#f7f4ff)] p-4">
            <div className="text-xs font-medium">Architect is a proposal engine</div>
            <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
              It never changes production directly. Every proposal becomes a version you can
              diff, test, and roll back.
            </p>
          </div>
        </div>
      </div>
    </PageShell>
  );
}
