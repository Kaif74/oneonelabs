"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import {
  ArrowRight,
  BookOpen,
  Building2,
  GitBranch,
  Headphones,
  LineChart,
  Mic,
  ShieldCheck,
  Sparkles,
  Wand2,
  Wrench,
} from "lucide-react";
import { toast } from "sonner";
import { PageShell } from "@/components/common/page-shell";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/input";
import { cn } from "@/lib/utils";

const examples = [
  {
    icon: Building2,
    title: "Hotel reservations",
    prompt:
      "Build a hotel reservation agent that checks availability, books rooms, and handles cancellations.",
    agentId: "hotel-reservation-agent",
  },
  {
    icon: Headphones,
    title: "Support triage",
    prompt:
      "Build a support agent that answers common questions, resolves what it can, and escalates the rest.",
    agentId: "support-triage-agent",
  },
  {
    icon: LineChart,
    title: "Lead qualification",
    prompt:
      "Build an outbound agent that qualifies leads with BANT and books demos for the sales team.",
    agentId: "lead-qualification-agent",
  },
];

export function ArchitectLanding() {
  const [prompt, setPrompt] = React.useState("");
  const router = useRouter();

  function start(text: string, agentId = "hotel-reservation-agent") {
    if (!text.trim()) return;
    if (typeof window !== "undefined") {
      window.sessionStorage.setItem("oneone.architect.prompt", text.trim());
    }
    toast("Opening Architect...", { description: "Your prompt is being drafted." });
    router.push(`/agents/${agentId}/architect`);
  }

  return (
    <PageShell narrow>
      <div className="relative overflow-hidden rounded-2xl border border-border bg-[linear-gradient(145deg,#fbfaf7_0%,#f8f5ff_55%,#fbfaf7_100%)] px-5 py-12 sm:px-10 sm:py-16">
        <div className="dot-grid pointer-events-none absolute inset-0 opacity-30" />
        <div className="pointer-events-none absolute left-1/2 top-0 size-[420px] -translate-x-1/2 -translate-y-1/2 rounded-full bg-[#e9dcff] blur-3xl opacity-40" />
        <div className="relative mx-auto max-w-3xl text-center">
          <div className="inline-flex items-center gap-1.5 rounded-full border border-[#e3d7fa] bg-white/80 px-3 py-1 text-[10px] font-medium text-[#6d3fc0] shadow-sm backdrop-blur">
            <Sparkles className="size-3" /> Architect · Alpha
          </div>
          <h1 className="mt-4 text-balance text-[32px] font-semibold leading-[1.12] tracking-[-0.045em] sm:text-[44px]">
            Build a voice agent
            <br />
            by describing it.
          </h1>
          <p className="mx-auto mt-3 max-w-xl text-balance text-[13px] leading-relaxed text-muted-foreground">
            Architect drafts prompts, voices, tools, knowledge, procedures, and workflow
            branches. Review every change before it goes live.
          </p>

          <div className="mx-auto mt-7 max-w-2xl rounded-2xl border border-border bg-surface p-2 shadow-[0_18px_50px_-24px_rgba(20,20,19,0.35)]">
            <Textarea
              value={prompt}
              onChange={(event) => setPrompt(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  start(prompt);
                }
              }}
              placeholder="Describe the agent you want to build..."
              className="min-h-24 resize-none border-0 px-3 py-3 text-sm shadow-none focus:ring-0"
            />
            <div className="flex flex-wrap items-center justify-between gap-2 px-2 pb-1">
              <div className="flex items-center gap-1.5 text-[10px] text-subtle-foreground">
                <Mic className="size-3" /> Voice input coming soon
              </div>
              <Button
                variant="primary"
                size="sm"
                onClick={() => start(prompt)}
                disabled={!prompt.trim()}
              >
                Generate agent <ArrowRight className="size-3.5" />
              </Button>
            </div>
          </div>

          <div className="mt-4 flex flex-wrap items-center justify-center gap-1.5">
            <span className="text-[10px] text-subtle-foreground">Try</span>
            {[
              "A warm hotel booking agent",
              "A concise support triage agent",
              "An outbound SDR for webinars",
            ].map((item) => (
              <button
                key={item}
                type="button"
                onClick={() => setPrompt(item)}
                className="rounded-full border border-border bg-white/70 px-2.5 py-1 text-[10px] text-muted-foreground transition hover:border-border-strong hover:text-foreground"
              >
                {item}
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="mt-8">
        <div className="mb-3 flex items-end justify-between">
          <div>
            <h2 className="text-[13px] font-semibold">Start from an example</h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              These open the proposal flow with a pre-filled brief.
            </p>
          </div>
        </div>
        <div className="grid gap-3 sm:grid-cols-3">
          {examples.map((example) => {
            const Icon = example.icon;
            return (
              <button
                key={example.title}
                type="button"
                onClick={() => start(example.prompt, example.agentId)}
                className="group flex flex-col rounded-xl border border-border bg-surface p-4 text-left transition hover:border-border-strong hover:shadow-[0_8px_24px_-18px_rgba(20,20,19,0.3)]"
              >
                <div className="flex items-center justify-between">
                  <span className="grid size-8 place-items-center rounded-lg bg-[#f4eeff] text-[#6d3fc0]">
                    <Icon className="size-4" />
                  </span>
                  <ArrowRight className="size-3.5 text-subtle-foreground transition group-hover:translate-x-0.5 group-hover:text-foreground" />
                </div>
                <div className="mt-3 text-xs font-semibold">{example.title}</div>
                <p className="mt-1 line-clamp-2 text-[10px] leading-relaxed text-muted-foreground">
                  {example.prompt}
                </p>
              </button>
            );
          })}
        </div>
      </div>

      <div className="mt-8 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {[
          {
            icon: Wand2,
            title: "Prompt + voice",
            detail: "Tone, constraints, first message, and voice selection.",
          },
          {
            icon: Wrench,
            title: "Tools + knowledge",
            detail: "Wire webhooks and grounded knowledge automatically.",
          },
          {
            icon: GitBranch,
            title: "Procedures + flow",
            detail: "Draft deterministic branches and escalation paths.",
          },
          {
            icon: ShieldCheck,
            title: "Guardrails + tests",
            detail: "Attach safety checks and regression tests.",
          },
        ].map((feature) => {
          const Icon = feature.icon;
          return (
            <div key={feature.title} className="rounded-xl border border-border bg-surface p-4">
              <span className="grid size-8 place-items-center rounded-lg bg-surface-subtle text-muted-foreground">
                <Icon className="size-4" />
              </span>
              <div className="mt-2.5 text-xs font-medium">{feature.title}</div>
              <p className="mt-1 text-[10px] leading-relaxed text-muted-foreground">
                {feature.detail}
              </p>
            </div>
          );
        })}
      </div>

      <Card className="mt-8">
        <CardHeader>
          <div>
            <CardTitle>Recent builds</CardTitle>
            <CardDescription>Architect proposals from this workspace</CardDescription>
          </div>
          <Badge variant="outline">3 proposals</Badge>
        </CardHeader>
        <CardContent className="divide-y divide-border pt-0">
          {[
            {
              title: "Late checkout + warmer tone",
              agent: "Hotel Reservation Agent",
              time: "12 minutes ago",
              status: "Applied",
            },
            {
              title: "Enterprise discovery questions",
              agent: "Lead Qualification Agent",
              time: "Yesterday",
              status: "Draft",
            },
            {
              title: "Billing escalation path",
              agent: "Support Triage Agent",
              time: "Oct 23",
              status: "Discarded",
            },
          ].map((build) => (
            <div key={build.title} className="flex items-center gap-3 py-3 first:pt-0 last:pb-0">
              <span className="grid size-7 place-items-center rounded-md bg-[#f4eeff] text-[#6d3fc0]">
                <Sparkles className="size-3.5" />
              </span>
              <div className="min-w-0 flex-1">
                <div className="truncate text-[11px] font-medium">{build.title}</div>
                <div className="text-[10px] text-muted-foreground">
                  {build.agent} · {build.time}
                </div>
              </div>
              <Badge
                variant={
                  build.status === "Applied"
                    ? "success"
                    : build.status === "Draft"
                      ? "warning"
                      : "neutral"
                }
              >
                {build.status}
              </Badge>
            </div>
          ))}
        </CardContent>
      </Card>

      <div className="mt-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-surface px-4 py-3">
        <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
          <BookOpen className="size-3.5" /> Architect works on copies. Your live agent keeps
          running while you review.
        </div>
        <Button variant="secondary" size="sm" asChild>
          <a href="https://docs.pipecat.ai" target="_blank" rel="noreferrer">
            How it works <ArrowRight className="size-3.5" />
          </a>
        </Button>
      </div>
    </PageShell>
  );
}
