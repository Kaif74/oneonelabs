"use client";

import * as React from "react";
import {
  AlertTriangle,
  Check,
  ChevronRight,
  CircleAlert,
  Filter,
  Loader2,
  MessageSquare,
  Plus,
  Search,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import type { Issue, IssueStats } from "@/lib/types";
import {
  createIssue,
  deleteIssue,
  getIssueStats,
  listIssues,
  updateIssue,
} from "@/lib/oneone-api";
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
import { cn } from "@/lib/utils";

const severityStyles: Record<Issue["severity"], string> = {
  critical: "bg-danger-soft text-danger",
  high: "bg-danger-soft text-danger",
  medium: "bg-warning-soft text-warning",
  low: "bg-surface-strong text-muted-foreground",
};

const emptyStats: IssueStats = {
  total: 0,
  open: 0,
  investigating: 0,
  resolved: 0,
  ignored: 0,
  critical: 0,
  high: 0,
};

function formatDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

export function IssuesView({ agentId }: { agentId?: string }) {
  const [issues, setIssues] = React.useState<Issue[]>([]);
  const [stats, setStats] = React.useState<IssueStats>(emptyStats);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [tab, setTab] = React.useState("open");
  const [query, setQuery] = React.useState("");
  const [dialogOpen, setDialogOpen] = React.useState(false);
  const [busyId, setBusyId] = React.useState<string | null>(null);

  const refresh = React.useCallback(async () => {
    setLoading(true);
    try {
      const [nextIssues, nextStats] = await Promise.all([
        listIssues({ agentId }),
        getIssueStats(),
      ]);
      setIssues(nextIssues);
      setStats(nextStats);
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load issues.");
    } finally {
      setLoading(false);
    }
  }, [agentId]);

  React.useEffect(() => {
    void refresh();
  }, [refresh]);

  const filtered = issues.filter((issue) => {
    const matchesTab =
      tab === "all" ||
      (tab === "open" && (issue.status === "open" || issue.status === "investigating")) ||
      issue.status === tab;
    const matchesQuery = `${issue.title} ${issue.description} ${issue.assignee}`
      .toLowerCase()
      .includes(query.toLowerCase());
    return matchesTab && matchesQuery;
  });

  async function advance(issue: Issue) {
    const nextStatus = issue.status === "open" ? "investigating" : "resolved";
    setBusyId(issue.id);
    try {
      const updated = await updateIssue(issue.id, { status: nextStatus });
      setIssues((current) => current.map((item) => (item.id === issue.id ? updated : item)));
      setStats(await getIssueStats());
      toast.success(
        nextStatus === "investigating" ? "Issue marked investigating" : "Issue marked resolved"
      );
    } catch (cause) {
      toast.error("Could not update issue", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function remove(issue: Issue) {
    setBusyId(issue.id);
    try {
      await deleteIssue(issue.id);
      setIssues((current) => current.filter((item) => item.id !== issue.id));
      setStats(await getIssueStats());
      toast.success("Issue deleted");
    } catch (cause) {
      toast.error("Could not delete issue", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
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
          { label: "Open", value: stats.open },
          { label: "Investigating", value: stats.investigating },
          { label: "Critical + high", value: stats.critical + stats.high },
          { label: "Resolved", value: stats.resolved },
        ].map((stat) => (
          <div key={stat.label} className="bg-surface px-4 py-3.5">
            <div className="text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
              {stat.label}
            </div>
            <div className="mt-1 text-xl font-semibold tracking-[-0.03em]">{stat.value}</div>
          </div>
        ))}
      </div>

      {error ? (
        <div className="mb-4 flex items-center justify-between gap-3 rounded-xl border border-danger/30 bg-danger-soft px-4 py-3 text-[11px] text-danger">
          <span className="flex items-center gap-2">
            <AlertTriangle className="size-3.5" /> {error}
          </span>
          <Button variant="secondary" size="xs" onClick={() => void refresh()}>
            Retry
          </Button>
        </div>
      ) : null}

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
            {loading ? (
              <div className="flex items-center gap-2 py-10 text-[11px] text-muted-foreground">
                <Loader2 className="size-3.5 animate-spin" /> Loading issues...
              </div>
            ) : (
              filtered.map((issue) => (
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
                                : issue.status === "ignored"
                                  ? "neutral"
                                  : "neutral"
                          }
                          dot
                        >
                          {issue.status}
                        </Badge>
                      </div>
                      <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                        {issue.description || "No description"}
                      </p>
                      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[9px] text-subtle-foreground">
                        <span>Assignee · {issue.assignee || "Unassigned"}</span>
                        <span>Opened {formatDate(issue.createdAt)}</span>
                        {issue.conversationId ? (
                          <a
                            href={`/agents/${issue.agentId ?? agentId ?? ""}/conversations`}
                            className="flex items-center gap-1 text-muted-foreground hover:text-foreground hover:underline"
                          >
                            <MessageSquare className="size-2.5" /> {issue.conversationId}
                          </a>
                        ) : null}
                      </div>
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                      {issue.status !== "resolved" && issue.status !== "ignored" ? (
                        <Button
                          variant="secondary"
                          size="xs"
                          disabled={busyId === issue.id}
                          onClick={() => void advance(issue)}
                        >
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
                      <button
                        type="button"
                        className="grid size-7 place-items-center rounded-md text-muted-foreground transition hover:bg-surface-strong hover:text-danger"
                        aria-label={`Delete ${issue.title}`}
                        disabled={busyId === issue.id}
                        onClick={() => void remove(issue)}
                      >
                        <Trash2 className="size-3.5" />
                      </button>
                      <ChevronRight className="size-3.5 text-subtle-foreground" />
                    </div>
                  </div>
                </Card>
              ))
            )}
            {!loading && filtered.length === 0 ? (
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
                Move an issue from open to investigating to resolved. Every change is recorded
                against the workspace so the team can audit what was fixed.
              </p>
            </CardContent>
          </Card>
        </div>
      </div>

      <ReportIssueDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        agentId={agentId}
        onCreate={async (input) => {
          try {
            const issue = await createIssue(input);
            setIssues((current) => [issue, ...current]);
            setStats(await getIssueStats());
            setTab("open");
            toast.success("Issue reported");
          } catch (cause) {
            toast.error("Could not report issue", {
              description: cause instanceof Error ? cause.message : "Check the API connection.",
            });
          }
        }}
      />
    </PageShell>
  );
}

function ReportIssueDialog({
  open,
  onOpenChange,
  agentId,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  agentId?: string;
  onCreate: (input: {
    title: string;
    description: string;
    severity: Issue["severity"];
    agentId: string | null;
  }) => Promise<void>;
}) {
  const [title, setTitle] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [severity, setSeverity] = React.useState<Issue["severity"]>("medium");
  const [submitting, setSubmitting] = React.useState(false);

  async function submit() {
    if (!title.trim()) return;
    setSubmitting(true);
    try {
      await onCreate({
        title: title.trim(),
        description: description.trim(),
        severity,
        agentId: agentId ?? null,
      });
      onOpenChange(false);
      setTitle("");
      setDescription("");
      setSeverity("medium");
    } finally {
      setSubmitting(false);
    }
  }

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
            <Select
              value={severity}
              onValueChange={(value) => setSeverity(value as Issue["severity"])}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="critical">Critical</SelectItem>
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
            disabled={!title.trim() || submitting}
            onClick={() => void submit()}
          >
            {submitting ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Create issue
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
