"use client";

import * as React from "react";
import {
  CheckCircle2,
  ChevronRight,
  FlaskConical,
  Loader2,
  Play,
  Plus,
  Search,
  Sparkles,
  TestTube2,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import type { AgentTest, TestStatus } from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { TestStatusBadge } from "@/components/common/status-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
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
import { agentTests as initialTests } from "@/lib/mock-data";
import { cn } from "@/lib/utils";

export function TestsView({ agentId }: { agentId?: string }) {
  const [tests, setTests] = React.useState(initialTests);
  const [tab, setTab] = React.useState("all");
  const [query, setQuery] = React.useState("");
  const [runningId, setRunningId] = React.useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = React.useState(false);

  const filtered = tests.filter((test) => {
    const matchesTab = tab === "all" || test.type.toLowerCase() === tab;
    const matchesQuery = `${test.name} ${test.description}`
      .toLowerCase()
      .includes(query.toLowerCase());
    return matchesTab && matchesQuery;
  });

  const passing = tests.filter((test) => test.status === "passed").length;
  const failing = tests.filter((test) => test.status === "failed").length;
  const totalRuns = tests.reduce((sum, test) => sum + test.runs, 0);
  const passRate = Math.round(
    (tests.filter((test) => test.status === "passed").length / Math.max(tests.length, 1)) * 100
  );

  function runTest(test: AgentTest) {
    if (runningId) return;
    setRunningId(test.id);
    toast(`Running “${test.name}”...`);
    window.setTimeout(() => {
      setTests((current) =>
        current.map((item) =>
          item.id === test.id
            ? {
                ...item,
                status: "passed" as TestStatus,
                passRate: 100,
                runs: item.runs + 1,
                lastRun: "Just now",
              }
            : item
        )
      );
      setRunningId(null);
      toast.success(`“${test.name}” passed`, {
        description: "12/12 turns · 1 tool call · mock simulation",
      });
    }, 1400);
  }

  function runAll() {
    const targets = tests.filter((test) => test.status !== "passed");
    if (targets.length === 0) {
      toast.success("All tests are already passing");
      return;
    }
    toast(`Running ${targets.length} tests...`);
    window.setTimeout(() => {
      setTests((current) =>
        current.map((item) =>
          item.status !== "passed"
            ? {
                ...item,
                status: "passed" as TestStatus,
                passRate: 100,
                runs: item.runs + 1,
                lastRun: "Just now",
              }
            : item
        )
      );
      toast.success(`${targets.length} tests passed`, {
        description: "Mock suite run completed in 4.2 seconds.",
      });
    }, 2200);
  }

  return (
    <PageShell>
      <PageHeader
        title="Tests"
        description="Catch regressions before they reach a caller with repeatable scenario tests."
        actions={
          <>
            <Button variant="secondary" size="sm" onClick={runAll}>
              <Play className="size-3.5" /> Run all
            </Button>
            <Button variant="primary" size="sm" onClick={() => setDialogOpen(true)}>
              <Plus className="size-3.5" /> Create test
            </Button>
          </>
        }
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Test suite", value: tests.length, detail: "scenarios, tools, guardrails" },
          { label: "Passing", value: `${passRate}%`, detail: `${passing} of ${tests.length} tests` },
          { label: "Failing", value: failing, detail: "needs attention" },
          { label: "Total runs", value: totalRuns, detail: "last 7 days" },
        ].map((stat) => (
          <div key={stat.label} className="bg-surface px-4 py-3.5">
            <div className="text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
              {stat.label}
            </div>
            <div className="mt-1 text-xl font-semibold tracking-[-0.03em]">{stat.value}</div>
            <div className="mt-0.5 text-[10px] text-muted-foreground">{stat.detail}</div>
          </div>
        ))}
      </div>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList>
            <TabsTrigger value="all">All</TabsTrigger>
            <TabsTrigger value="scenario">Scenarios</TabsTrigger>
            <TabsTrigger value="tool">Tools</TabsTrigger>
            <TabsTrigger value="guardrail">Guardrails</TabsTrigger>
          </TabsList>
        </Tabs>
        <div className="relative ml-auto min-w-[200px] max-w-[280px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search tests..."
            className="h-8 pl-8 text-xs"
          />
        </div>
      </div>

      <Card className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[820px] text-left">
            <thead>
              <tr className="border-b border-border bg-surface-subtle/60 text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
                <th className="px-4 py-2.5 font-medium">Test</th>
                <th className="px-3 py-2.5 font-medium">Type</th>
                <th className="px-3 py-2.5 font-medium">Status</th>
                <th className="px-3 py-2.5 font-medium">Pass rate</th>
                <th className="px-3 py-2.5 font-medium">Runs</th>
                <th className="px-3 py-2.5 font-medium">Last run</th>
                <th className="w-24 px-3 py-2.5" />
              </tr>
            </thead>
            <tbody>
              {filtered.map((test) => {
                const running = runningId === test.id;
                return (
                  <tr
                    key={test.id}
                    className="group border-b border-border last:border-0 hover:bg-surface-subtle/50"
                  >
                    <td className="px-4 py-3">
                      <div className="flex items-start gap-2.5">
                        <span
                          className={cn(
                            "mt-0.5 grid size-7 shrink-0 place-items-center rounded-md",
                            test.type === "Scenario"
                              ? "bg-[#eef3ff] text-[#2d5bb8]"
                              : test.type === "Tool"
                                ? "bg-[#fdf6e9] text-[#8a6114]"
                                : "bg-[#f4eeff] text-[#6d3fc0]"
                          )}
                        >
                          {test.type === "Scenario" ? (
                            <TestTube2 className="size-3.5" />
                          ) : test.type === "Tool" ? (
                            <FlaskConical className="size-3.5" />
                          ) : (
                            <Sparkles className="size-3.5" />
                          )}
                        </span>
                        <div className="min-w-0">
                          <div className="text-xs font-medium">{test.name}</div>
                          <div className="mt-0.5 max-w-[430px] truncate text-[10px] text-muted-foreground">
                            {test.description}
                          </div>
                        </div>
                      </div>
                    </td>
                    <td className="px-3 py-3">
                      <Badge variant="outline">{test.type}</Badge>
                    </td>
                    <td className="px-3 py-3">
                      {running ? (
                        <Badge variant="info" dot>
                          Running
                        </Badge>
                      ) : (
                        <TestStatusBadge status={test.status} />
                      )}
                    </td>
                    <td className="px-3 py-3">
                      <div className="flex items-center gap-2">
                        <div className="h-1.5 w-20 overflow-hidden rounded-full bg-surface-strong">
                          <div
                            className={cn(
                              "h-full rounded-full",
                              test.passRate === 100
                                ? "bg-success"
                                : test.passRate > 0
                                  ? "bg-warning"
                                  : "bg-border-strong"
                            )}
                            style={{ width: `${test.passRate}%` }}
                          />
                        </div>
                        <span className="font-mono text-[10px] text-muted-foreground">
                          {test.passRate}%
                        </span>
                      </div>
                    </td>
                    <td className="px-3 py-3 font-mono text-[11px] text-muted-foreground">
                      {test.runs}
                    </td>
                    <td className="px-3 py-3 text-[11px] text-subtle-foreground">
                      {test.lastRun}
                    </td>
                    <td className="px-3 py-3">
                      <Button
                        variant="secondary"
                        size="xs"
                        onClick={() => runTest(test)}
                        disabled={running || Boolean(runningId)}
                      >
                        {running ? (
                          <Loader2 className="size-3 animate-spin" />
                        ) : (
                          <Play className="size-3" />
                        )}
                        {running ? "Running" : "Run"}
                      </Button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {filtered.length === 0 ? (
          <div className="px-4 py-12 text-center text-xs text-muted-foreground">
            No tests match that search.
          </div>
        ) : null}
      </Card>

      <div className="mt-5 grid gap-3 lg:grid-cols-2">
        <Card className="flex items-start gap-3 p-4">
          <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-success-soft text-success">
            <CheckCircle2 className="size-4" />
          </span>
          <div>
            <h3 className="text-xs font-semibold">Every test is versioned</h3>
            <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
              Tests run against the draft prompt before publish and against production on a
              schedule. Wire this to the FastAPI test runner next.
            </p>
          </div>
        </Card>
        <Card className="flex items-start gap-3 p-4">
          <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-danger-soft text-danger">
            <XCircle className="size-4" />
          </span>
          <div className="min-w-0 flex-1">
            <h3 className="text-xs font-semibold">Out-of-hours transfer is failing</h3>
            <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
              The agent says it will transfer, but hangs up instead. Review the last failed run
              or adjust the transfer node.
            </p>
            <Button variant="ghost" size="xs" className="mt-1.5 px-0" asChild>
              <a href={agentId ? `/agents/${agentId}/workflow` : "/agents"}>
                Open workflow <ChevronRight className="size-3" />
              </a>
            </Button>
          </div>
        </Card>
      </div>

      <AddTestDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        onCreate={(test) => {
          setTests((current) => [test, ...current]);
          toast.success("Test created", {
            description: "Run it now or include it in the next suite run.",
          });
        }}
      />
    </PageShell>
  );
}

function AddTestDialog({
  open,
  onOpenChange,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreate: (test: AgentTest) => void;
}) {
  const [name, setName] = React.useState("Late checkout request");
  const [type, setType] = React.useState<AgentTest["type"]>("Scenario");
  const [description, setDescription] = React.useState(
    "Guest asks for a late checkout and the agent confirms availability."
  );

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Create a test</DialogTitle>
          <DialogDescription>
            Describe the situation and the expected behavior. The runner replays it against the
            agent.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field label="Test name">
            <Input value={name} onChange={(event) => setName(event.target.value)} />
          </Field>
          <Field label="Type">
            <Select value={type} onValueChange={(value) => setType(value as AgentTest["type"])}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="Scenario">Scenario</SelectItem>
                <SelectItem value="Tool">Tool</SelectItem>
                <SelectItem value="Guardrail">Guardrail</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field
            label="Scenario"
            description="Write the caller's opening line and the behavior that must happen."
          >
            <Textarea
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              className="min-h-24"
            />
          </Field>
          <Field label="Success criteria" hint="Optional">
            <Input placeholder="Agent offers late checkout and confirms the fee" />
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            onClick={() => {
              onCreate({
                id: `test_${Date.now()}`,
                name,
                description,
                type,
                status: "not_run",
                passRate: 0,
                runs: 0,
                lastRun: "Never",
              });
              onOpenChange(false);
            }}
            disabled={!name.trim()}
          >
            Create test
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
