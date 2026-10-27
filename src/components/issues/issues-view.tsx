"use client";

import * as React from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  Check,
  ChevronRight,
  CircleAlert,
  Filter,
  MessageSquare,
  Plus,
  Search,
} from "lucide-react";
import { toast } from "sonner";
import type { Issue } from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Field, Input, Textarea } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { issues as initialIssues } from "@/lib/mock-data";
import { cn } from "@/lib/utils";

const severityStyles = {
  high: "bg-danger-soft text-danger",
  medium: "bg-warning-soft text-warning",
  low: "bg-surface-strong text-muted-foreground",
};

export function IssuesView({ agentId }: { agentId?: string }) {
  const [issues, setIssues] = React.useState(initialIssues);
  const [tab, setTab] = React.useState("open");
  const [query, setQuery] = React.useState("");
  const [dialogOpen, setDialogOpen] = React.useState(false);

  const filtered = issues.filter((issue) => {
    const matchesTab =
      tab === "all" ||
      (tab === "open" && (issue.status === "open" || issue.status === "investigating")) ||
      issue.status === tab;
    const matchesQuery = `${issue.title} ${issue.description}`
      .toLowerCase()
      .includes(query.toLowerCase());
    return matchesTab && matchesQuery;
  });

  function advance(issue: Issue) {
    const nextStatus = issue.status === "open" ? "investigating" : "resolved";
    setIssues((current) =>
      current.map((item) => (item.id === issue.id ? { ...item, status: nextStatus } : item))
    );
    toast.success(
      nextStatus === "investigating" ? "Issue marked investigating" : "Issue marked resolved"
    );
  }

  return (
    <PageShell>
      <PageHeader
        title="Issues"
        description="Quality problems surfaced by evaluations, guardrails, and customer feedback."
        actions={
          <Button variant="primary" size="sm" onClick={() => setDialogOpen(true)}>
            <Plus className="size-3.5" /> Report issue
          </Button>
        }
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Open", value: issues.filter((issue) => issue.status === "open").length },
          {
            label: "Investigating",
            value: issues.filter((issue) => issue.status === "investigating").length,
          },
          {
            label: "High severity",
            value: issues.filter((issue) => issue.severity === "high" && issue.status !== "resolved").length,
          },
          { label: "Resolved", value: issues.filter((issue) => issue.status === "resolved").length },
        ].map((stat) => (
          <div key={stat.label} className="bg-surface px-4 py-3.5">
            <div className="text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
              {stat.label}
            </div>
            <div className="mt-1 text-xl font-semibold tracking-[-0.03em]">{stat.value}</div>
          </div>
        ))}
      </div>

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_320px]">
        <div>
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <Tabs value={tab} onValueChange={setTab}>
              <TabsList>
                <TabsTrigger value="open">Active</TabsTrigger>
                <TabsTrigger value="investigating">Investigating</TabsTrigger>
                <TabsTrigger value="resolved">Resolved</TabsTrigger>
                <TabsTrigger value="all">All</TabsTrigger>
              </TabsList>
            </Tabs>
            <div className="relative ml-auto min-w-[180px] max-w-[260px] flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
              <Input
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search issues..."
                className="h-8 pl-8 text-xs"
              />
            </div>
          </div>

          <div className="space-y-2.5">
            {filtered.map((issue) => (
              <Card key={issue.id} className="group p-4 transition hover:border-border-strong">
                <div className="flex items-start gap-3">
                  <span
                    className={cn(
                      "mt-0.5 grid size-8 shrink-0 place-items-center rounded-lg",
                      severityStyles[issue.severity]
                    )}
                  >
                    <AlertTriangle className="size-4" />
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-xs font-semibold">{issue.title}</h3>
                      <span
                        className={cn(
                          "rounded px-1.5 py-0.5 text-[9px] font-medium uppercase tracking-wide",
                          severityStyles[issue.severity]
                        )}
                      >
                        {issue.severity}
                      </span>
                      <Badge
                        variant={
                          issue.status === "resolved"
                            ? "success"
                            : issue.status === "investigating"
                              ? "warning"
                              : "neutral"
                        }
                        dot
                      >
                        {issue.status}
                      </Badge>
                    </div>
                    <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                      {issue.description}
                    </p>
                    <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[9px] text-subtle-foreground">
                      <span>Owner · {issue.owner}</span>
                      <span>Opened {issue.createdAt}</span>
                      {issue.conversationId ? (
                        <a
                          href={`/agents/${agentId ?? "hotel-reservation-agent"}/conversations`}
                          className="flex items-center gap-1 text-muted-foreground hover:text-foreground hover:underline"
                        >
                          <MessageSquare className="size-2.5" /> {issue.conversationId}
                        </a>
                      ) : null}
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    {issue.status !== "resolved" ? (
                      <Button variant="secondary" size="xs" onClick={() => advance(issue)}>
                        {issue.status === "open" ? (
                          <>
                            <CircleAlert className="size-3" /> Investigate
                          </>
                        ) : (
                          <>
                            <Check className="size-3" /> Resolve
                          </>
                        )}
                      </Button>
                    ) : (
                      <Badge variant="success">
                        <Check className="mr-0.5 size-2.5" /> Done
                      </Badge>
                    )}
                    <ChevronRight className="size-3.5 text-subtle-foreground" />
                  </div>
                </div>
              </Card>
            ))}
            {filtered.length === 0 ? (
              <div className="rounded-xl border border-dashed border-border-strong px-6 py-14 text-center">
                <Check className="mx-auto size-5 text-success" />
                <p className="mt-2 text-xs font-medium">Nothing here</p>
                <p className="mt-1 text-[11px] text-muted-foreground">
                  No issues match this filter.
                </p>
              </div>
            ) : null}
          </div>
        </div>

        <div className="space-y-5">
          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>How issues are detected</CardTitle>
                <CardDescription>Signals from the evaluation layer</CardDescription>
              </div>
            </CardHeader>
            <CardContent className="space-y-3">
              {[
                { title: "LLM judge", detail: "Low task completion or accuracy scores" },
                { title: "Guardrail events", detail: "Blocked topics or prompt injection attempts" },
                { title: "Negative sentiment", detail: "Frustration patterns in transcripts" },
                { title: "Customer feedback", detail: "Thumbs down or CSAT below 3" },
                { title: "Failed tests", detail: "Scenario regressions after a change" },
              ].map((item) => (
                <div key={item.title} className="flex items-start gap-2.5">
                  <span className="mt-1 size-1.5 shrink-0 rounded-full bg-foreground/60" />
                  <div>
                    <div className="text-[11px] font-medium">{item.title}</div>
                    <div className="text-[10px] text-muted-foreground">{item.detail}</div>
                  </div>
                </div>
              ))}
            </CardContent>
          </Card>

          <Card className="bg-[linear-gradient(145deg,#fcfbf7,#f7f4ff)]">
            <CardContent className="p-4">
              <div className="flex items-center gap-2 text-xs font-medium">
                <Filter className="size-3.5 text-[#6d4aff]" /> Triage workflow
              </div>
              <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
                Convert an issue into a regression test with one click. The test runs on every
                draft publish and keeps the fix from slipping.
              </p>
              <Button variant="secondary" size="sm" className="mt-3">
                Create test from issue
              </Button>
            </CardContent>
          </Card>
        </div>
      </div>

      <ReportIssueDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        onCreate={(issue) => {
          setIssues((current) => [issue, ...current]);
          setTab("open");
          toast.success("Issue reported");
        }}
      />
    </PageShell>
  );
}

function ReportIssueDialog({
  open,
  onOpenChange,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreate: (issue: Issue) => void;
}) {
  const [title, setTitle] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [severity, setSeverity] = React.useState<Issue["severity"]>("medium");

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Report an issue</DialogTitle>
          <DialogDescription>
            Capture a quality problem and link it to the conversation that exposed it.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field label="Title">
            <Input
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              placeholder="Agent gave an incorrect refund policy"
            />
          </Field>
          <Field label="Severity">
            <Select value={severity} onValueChange={(value) => setSeverity(value as Issue["severity"])}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="high">High</SelectItem>
                <SelectItem value="medium">Medium</SelectItem>
                <SelectItem value="low">Low</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field label="What happened?">
            <Textarea
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="Describe the behavior and the expected outcome..."
              className="min-h-24"
            />
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            disabled={!title.trim()}
            onClick={() => {
              onCreate({
                id: `iss_${Date.now()}`,
                title,
                description,
                severity,
                status: "open",
                owner: "Inni",
                createdAt: "Just now",
              });
              onOpenChange(false);
              setTitle("");
              setDescription("");
            }}
          >
            Create issue
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
