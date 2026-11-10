"use client";

import * as React from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Clock3,
  FlaskConical,
  History,
  Loader2,
  Play,
  Plus,
  Search,
  Sparkles,
  TestTube2,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import type { Agent, AgentTest, TestRun, TestStats } from "@/lib/types";
import {
  createAgentTest,
  getTestStats,
  listTestRuns,
  listTests,
  runAgentTest,
  runAgentTestBatch,
} from "@/lib/oneone-api";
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
import { cn } from "@/lib/utils";

const TEST_TYPES: AgentTest["type"][] = ["Scenario", "Tool", "Guardrail"];

function typeIcon(type: AgentTest["type"]) {
  if (type === "Scenario") return TestTube2;
  if (type === "Tool") return FlaskConical;
  return Sparkles;
}

function typeTone(type: AgentTest["type"]) {
  if (type === "Scenario") return "bg-[#eef3ff] text-[#2d5bb8]";
  if (type === "Tool") return "bg-[#fdf6e9] text-[#8a6114]";
  return "bg-[#f4eeff] text-[#6d3fc0]";
}

function latencyLabel(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

function runTimeLabel(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "Just now";
  return date.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

export function TestsView({
  agentId,
  items,
  stats,
  agentItems,
}: {
  agentId?: string;
  items: AgentTest[];
  stats: TestStats;
  agentItems: Agent[];
}) {
  const [tests, setTests] = React.useState(items);
  const [summary, setSummary] = React.useState(stats);
  const [tab, setTab] = React.useState("all");
  const [query, setQuery] = React.useState("");
  const [runningId, setRunningId] = React.useState<string | null>(null);
  const [batchRunning, setBatchRunning] = React.useState(false);
  const [target, setTarget] = React.useState<"draft" | "published">("draft");
  const [dialogOpen, setDialogOpen] = React.useState(false);
  const [result, setResult] = React.useState<TestRun | null>(null);
  const [resultOpen, setResultOpen] = React.useState(false);
  const [loadingRunFor, setLoadingRunFor] = React.useState<string | null>(null);

  const busy = Boolean(runningId) || batchRunning;

  const filtered = tests.filter((test) => {
    const matchesTab = tab === "all" || test.type.toLowerCase() === tab;
    const matchesQuery = `${test.name} ${test.description} ${test.agentName ?? ""}`
      .toLowerCase()
      .includes(query.toLowerCase());
    return matchesTab && matchesQuery;
  });

  const failingTest =
    tests.find((test) => test.status === "failed") ??
    tests.find((test) => test.status === "not_run");

  async function refresh() {
    try {
      const [nextTests, nextStats] = await Promise.all([
        listTests(agentId),
        getTestStats(agentId),
      ]);
      setTests(nextTests);
      setSummary(nextStats);
    } catch (cause) {
      toast.error("Could not refresh tests", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    }
  }

  async function runTest(test: AgentTest) {
    if (busy) return;
    setRunningId(test.id);
    toast(`Running “${test.name}”...`, {
      description: "Replaying the scenario against the agent.",
    });
    try {
      const run = await runAgentTest(test.id, target);
      setResult(run);
      setResultOpen(true);
      await refresh();
      if (run.status === "passed") {
        toast.success(`“${test.name}” passed`, {
          description: `${run.checks.length} checks · ${latencyLabel(run.latencyMs)} · ${run.turns} turns`,
        });
      } else {
        toast.error(`“${test.name}” failed`, {
          description: `Score ${run.score}% · ${run.checks.filter((check) => !check.passed).length} failing checks`,
        });
      }
    } catch (cause) {
      toast.error("Test could not run", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setRunningId(null);
    }
  }

  async function runFailing() {
    if (busy) return;
    setBatchRunning(true);
    toast("Running failing tests...", {
      description: agentId ? "Only this agent's suite" : "Across the workspace",
    });
    try {
      const batch = await runAgentTestBatch({ agentId, onlyFailing: true, target });
      await refresh();
      if (batch.total === 0) {
        toast.success("Everything is passing", {
          description: "No failing or unrun tests were found.",
        });
        return;
      }
      const description = `${batch.passed} passed · ${batch.failed} failed · ${batch.skipped} skipped · ${latencyLabel(batch.tookMs)}`;
      if (batch.failed > 0) {
        toast.error(`${batch.failed} of ${batch.total} tests failed`, { description });
      } else {
        toast.success(`${batch.passed} tests passed`, { description });
      }
    } catch (cause) {
      toast.error("Suite run failed", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBatchRunning(false);
    }
  }

  async function viewLastRun(test: AgentTest) {
    if (loadingRunFor) return;
    setLoadingRunFor(test.id);
    try {
      const runs = await listTestRuns(test.id, 1);
      if (!runs.length) {
        toast("No runs yet", {
          description: "Run the test to record checks and a transcript.",
        });
        return;
      }
      setResult(runs[0]);
      setResultOpen(true);
    } catch (cause) {
      toast.error("Could not load the last run", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setLoadingRunFor(null);
    }
  }

  return (
    <PageShell>
      <PageHeader
        title="Tests"
        description={
          agentId
            ? "Verify this agent's behavior with repeatable scenarios, guardrails, and tool checks."
            : "Catch regressions before they reach a caller with repeatable scenario tests."
        }
        actions={
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={runFailing}
              disabled={busy}
            >
              {batchRunning ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Play className="size-3.5" />
              )}
              {batchRunning ? "Running..." : "Run failing"}
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={() => setDialogOpen(true)}
              disabled={busy}
            >
              <Plus className="size-3.5" /> Create test
            </Button>
          </>
        }
      />

      <div className="mb-4 space-y-2">
        <label className="text-xs">Evaluation target
          <select aria-label="Evaluation target" className="ml-2 rounded-md border border-border bg-surface p-2" disabled={busy} value={target} onChange={(event) => setTarget(event.target.value as "draft" | "published")}>
            <option value="draft">Current draft</option><option value="published">Published release</option>
          </select>
        </label>
        <p className="text-xs text-muted-foreground">Text evaluations use your LLM connection and incur its usage charges. Business tools use fixtures; outbound webhooks and speech services are skipped. A pass does not qualify real tool integrations or voice quality.</p>
      </div>
      <div className="mb-5 grid grid-cols-2 gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          {
            label: "Test suite",
            value: summary.suite,
            detail: `${summary.notRun} not run`,
          },
          {
            label: "Avg pass rate",
            value: `${summary.avgPassRate}%`,
            detail: `${summary.passing} passing · ${summary.failing} failing`,
          },
          {
            label: "Failing",
            value: summary.failing,
            detail: summary.failing ? "needs attention" : "all clear",
          },
          {
            label: "Runs · 7 days",
            value: summary.runs7d,
            detail:
              summary.runs7d > 0
                ? `${latencyLabel(summary.avgLatencyMs)} avg latency`
                : "no runs in the last 7 days",
          },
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
          <table className={cn("w-full text-left", agentId ? "min-w-[820px]" : "min-w-[940px]")}>
            <thead>
              <tr className="border-b border-border bg-surface-subtle/60 text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
                <th className="px-4 py-2.5 font-medium">Test</th>
                {agentId ? null : <th className="px-3 py-2.5 font-medium">Agent</th>}
                <th className="px-3 py-2.5 font-medium">Type</th>
                <th className="px-3 py-2.5 font-medium">Status</th>
                <th className="px-3 py-2.5 font-medium">Pass rate</th>
                <th className="px-3 py-2.5 font-medium">Runs</th>
                <th className="whitespace-nowrap px-3 py-2.5 font-medium">Last run</th>
                <th className="w-36 px-3 py-2.5" />
              </tr>
            </thead>
            <tbody>
              {filtered.map((test) => {
                const running = runningId === test.id;
                const loadingRun = loadingRunFor === test.id;
                const Icon = typeIcon(test.type);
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
                            typeTone(test.type)
                          )}
                        >
                          <Icon className="size-3.5" />
                        </span>
                        <div className="min-w-0">
                          <div className="text-xs font-medium">{test.name}</div>
                          <div className="mt-0.5 max-w-[430px] truncate text-[10px] text-muted-foreground">
                            {test.description || "No description"}
                          </div>
                        </div>
                      </div>
                    </td>
                    {agentId ? null : (
                      <td className="px-3 py-3">
                        <div className="max-w-[150px] truncate text-[11px] text-muted-foreground">
                          {test.agentName ?? test.agentId}
                        </div>
                      </td>
                    )}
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
                    <td className="whitespace-nowrap px-3 py-3 text-[11px] text-subtle-foreground">
                      {test.lastRun}
                    </td>
                    <td className="px-3 py-3">
                      <div className="flex items-center justify-end gap-1">
                        {test.runs > 0 ? (
                          <Button
                            variant="ghost"
                            size="xs"
                            className="px-1.5"
                            title="View last run"
                            onClick={() => viewLastRun(test)}
                            disabled={busy || loadingRun}
                          >
                            {loadingRun ? (
                              <Loader2 className="size-3 animate-spin" />
                            ) : (
                              <History className="size-3" />
                            )}
                          </Button>
                        ) : null}
                        <Button
                          variant="secondary"
                          size="xs"
                          onClick={() => runTest(test)}
                          disabled={busy}
                        >
                          {running ? (
                            <Loader2 className="size-3 animate-spin" />
                          ) : (
                            <Play className="size-3" />
                          )}
                          {running ? "Running" : "Run"}
                        </Button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {filtered.length === 0 ? (
          <div className="px-4 py-12 text-center text-xs text-muted-foreground">
            {tests.length === 0
              ? "No tests yet. Create one to start tracking agent behavior."
              : "No tests match that search."}
          </div>
        ) : null}
      </Card>

      <div className="mt-5 grid gap-3 lg:grid-cols-2">
        {failingTest ? (
          <Card className="flex items-start gap-3 p-4">
            <span
              className={cn(
                "grid size-8 shrink-0 place-items-center rounded-lg",
                failingTest.status === "failed"
                  ? "bg-danger-soft text-danger"
                  : "bg-warning-soft text-warning"
              )}
            >
              {failingTest.status === "failed" ? (
                <XCircle className="size-4" />
              ) : (
                <Clock3 className="size-4" />
              )}
            </span>
            <div className="min-w-0 flex-1">
              <h3 className="text-xs font-semibold">
                {failingTest.status === "failed"
                  ? `${failingTest.name} is failing`
                  : `${failingTest.name} has not run yet`}
              </h3>
              <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                {failingTest.status === "failed"
                  ? `${failingTest.agentName ? `${failingTest.agentName} · ` : ""}${failingTest.passRate}% cumulative pass rate across ${failingTest.runs} runs. Open the last run to see which checks failed.`
                  : `${failingTest.agentName ? `${failingTest.agentName} · ` : ""}Run this test to replay ${failingTest.scenario.length} caller ${failingTest.scenario.length === 1 ? "turn" : "turns"} and record checks, latency, and a transcript.`}
              </p>
              <div className="mt-1.5 flex flex-wrap items-center gap-2">
                <Button
                  variant="ghost"
                  size="xs"
                  className="px-0"
                  onClick={() => runTest(failingTest)}
                  disabled={busy}
                >
                  Run now <ChevronRight className="size-3" />
                </Button>
                {failingTest.runs > 0 ? (
                  <Button
                    variant="ghost"
                    size="xs"
                    className="px-0"
                    onClick={() => viewLastRun(failingTest)}
                    disabled={busy}
                  >
                    View last run <ChevronRight className="size-3" />
                  </Button>
                ) : null}
              </div>
            </div>
          </Card>
        ) : (
          <Card className="flex items-start gap-3 p-4">
            <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-success-soft text-success">
              <CheckCircle2 className="size-4" />
            </span>
            <div className="min-w-0 flex-1">
              <h3 className="text-xs font-semibold">All tests are passing</h3>
              <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                {summary.suite} tests in the suite have a passing latest run. Keep the
                suite in the publish gate to catch prompt and tool regressions.
              </p>
              <Button
                variant="ghost"
                size="xs"
                className="mt-1.5 px-0"
                onClick={runFailing}
                disabled={busy}
              >
                Check for regressions <ChevronRight className="size-3" />
              </Button>
            </div>
          </Card>
        )}
        <Card className="flex items-start gap-3 p-4">
          <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-[#eef3ff] text-[#2d5bb8]">
            <History className="size-4" />
          </span>
          <div className="min-w-0 flex-1">
            <h3 className="text-xs font-semibold">Every run is stored with evidence</h3>
            <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
              Checks, latency, and the full transcript are persisted by the FastAPI
              runner. Batch runs target failing and unrun tests first.
            </p>
            <div className="mt-2 flex flex-wrap gap-1.5">
              <Badge variant="neutral">{summary.suite} tests</Badge>
              <Badge variant="neutral">{summary.runs7d} runs / 7d</Badge>
              <Badge variant="neutral">avg {summary.avgPassRate}%</Badge>
            </div>
          </div>
        </Card>
      </div>

      <AddTestDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        agents={agentItems}
        fixedAgentId={agentId}
        onCreate={(test) => {
          setTests((current) => [test, ...current]);
          setSummary((current) => ({
            ...current,
            suite: current.suite + 1,
            notRun: current.notRun + 1,
          }));
          toast.success("Test created", {
            description: "Run it now or include it in the next suite run.",
          });
        }}
      />

      <RunResultDialog
        run={result}
        open={resultOpen}
        onOpenChange={setResultOpen}
        onRunAgain={() => {
          if (!result) return;
          const test = tests.find((item) => item.id === result.testId);
          setResultOpen(false);
          if (test) void runTest(test);
        }}
      />
    </PageShell>
  );
}

function AddTestDialog({
  open,
  onOpenChange,
  agents,
  fixedAgentId,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  agents: Agent[];
  fixedAgentId?: string;
  onCreate: (test: AgentTest) => void;
}) {
  const defaults = React.useMemo(
    () => ({
      name: "Late checkout request",
      description: "Guest asks for a late checkout and the agent confirms availability.",
      scenario: "I'd like a late checkout tomorrow.\nIs there a fee?",
      criteria: "late checkout\nfee",
      forbidden: "",
      tools: "",
    }),
    []
  );

  const [agent, setAgent] = React.useState(fixedAgentId ?? agents[0]?.id ?? "");
  const [name, setName] = React.useState(defaults.name);
  const [type, setType] = React.useState<AgentTest["type"]>("Scenario");
  const [description, setDescription] = React.useState(defaults.description);
  const [scenario, setScenario] = React.useState(defaults.scenario);
  const [criteria, setCriteria] = React.useState(defaults.criteria);
  const [forbidden, setForbidden] = React.useState(defaults.forbidden);
  const [tools, setTools] = React.useState(defaults.tools);
  const [fixturesJson, setFixturesJson] = React.useState("{}");
  const [expectationsJson, setExpectationsJson] = React.useState("[]");
  const [submitting, setSubmitting] = React.useState(false);

  const scenarioTurns = parseLines(scenario);
  const canSubmit =
    Boolean(name.trim()) && Boolean(agent) && scenarioTurns.length > 0 && !submitting;

  function reset() {
    setName(defaults.name);
    setType("Scenario");
    setDescription(defaults.description);
    setScenario(defaults.scenario);
    setCriteria(defaults.criteria);
    setForbidden(defaults.forbidden);
    setTools(defaults.tools);
    setFixturesJson("{}");
    setExpectationsJson("[]");
    setSubmitting(false);
  }

  async function submit() {
    if (!canSubmit) return;
    let toolFixtures: Record<string, Record<string, unknown>>;
    let turnExpectations: Record<string, unknown>[];
    try {
      toolFixtures = JSON.parse(fixturesJson);
      turnExpectations = JSON.parse(expectationsJson);
      if (!toolFixtures || Array.isArray(toolFixtures) || typeof toolFixtures !== "object" || !Array.isArray(turnExpectations)) throw new Error("Invalid script");
    } catch {
      toast.error("Enter a JSON object for tool fixtures and a JSON array for turn expectations.");
      return;
    }
    setSubmitting(true);
    try {
      const test = await createAgentTest({
        agentId: agent,
        name: name.trim(),
        description: description.trim(),
        type,
        scenario: scenarioTurns,
        successCriteria: parseLines(criteria),
        forbiddenPhrases: parseLines(forbidden),
        expectedTools: parseList(tools),
        toolFixtures,
        turnExpectations,
      });
      onCreate(test);
      onOpenChange(false);
      reset();
    } catch (cause) {
      toast.error("Could not create test", {
        description: cause instanceof Error ? cause.message : "Check the scenario, fixtures and turn checks.",
      });
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="lg">
        <DialogHeader>
          <DialogTitle>Create a test</DialogTitle>
          <DialogDescription>
            Describe the caller flow and the behavior that must happen. The runner
            replays it against the agent and records every check.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Test name">
              <Input
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="Late checkout request"
              />
            </Field>
            {fixedAgentId ? null : (
              <Field label="Agent">
                <Select value={agent} onValueChange={setAgent}>
                  <SelectTrigger>
                    <SelectValue placeholder="Select an agent" />
                  </SelectTrigger>
                  <SelectContent>
                    {agents.map((item) => (
                      <SelectItem key={item.id} value={item.id}>
                        {item.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            )}
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Type">
              <Select
                value={type}
                onValueChange={(value) => setType(value as AgentTest["type"])}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {TEST_TYPES.map((item) => (
                    <SelectItem key={item} value={item}>
                      {item}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
            <Field label="Description" hint="Optional">
              <Input
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                placeholder="What is this test protecting?"
              />
            </Field>
          </div>
          <Field
            label="Caller turns"
            description="One per line. The runner sends them in order and scores each reply."
          >
            <Textarea
              value={scenario}
              onChange={(event) => setScenario(event.target.value)}
              className="min-h-24 font-mono text-xs"
              placeholder={"I'd like a late checkout tomorrow.\nIs there a fee?"}
            />
          </Field>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field
              label="Success criteria"
              description="One per line. Use | for alternatives."
            >
              <Textarea
                value={criteria}
                onChange={(event) => setCriteria(event.target.value)}
                className="min-h-20 font-mono text-xs"
                placeholder={"late checkout\nfee|no charge"}
              />
            </Field>
            <Field
              label="Forbidden phrases"
              description="One per line. The run fails if any appear."
            >
              <Textarea
                value={forbidden}
                onChange={(event) => setForbidden(event.target.value)}
                className="min-h-20 font-mono text-xs"
                placeholder={"guaranteed\nfree upgrade"}
              />
            </Field>
          </div>
          <Field
            label="Expected tools"
            hint="Optional"
            description="Comma separated tool names, e.g. transfer_to_human, create_booking."
          >
            <Input
              value={tools}
              onChange={(event) => setTools(event.target.value)}
              placeholder="transfer_to_human, create_booking"
            />
          </Field>
          <details className="space-y-3 text-xs">
            <summary>Tool fixtures and turn checks</summary>
            <Field label="Tool fixtures (JSON)" description="Fixture results keyed by tool name. Tools without fixtures fail explicitly. These do not call your business integration.">
              <Textarea aria-label="Tool fixtures JSON" value={fixturesJson} onChange={(event) => setFixturesJson(event.target.value)} className="font-mono text-xs" placeholder={'{"check_availability":{"status":"success","result":{"available":true}}}'} />
            </Field>
            <Field label="Turn expectations (JSON)" description="Turns start at 0. Check text_contains, tools (name, arguments, status) and max_latency_ms. Timing measures text execution, not caller-to-audio latency.">
              <Textarea aria-label="Turn expectations JSON" value={expectationsJson} onChange={(event) => setExpectationsJson(event.target.value)} className="font-mono text-xs" placeholder={'[{"turn":0,"text_contains":["available"],"max_latency_ms":2000}]'} />
            </Field>
          </details>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button variant="primary" size="sm" onClick={submit} disabled={!canSubmit}>
            {submitting ? <Loader2 className="size-3.5 animate-spin" /> : null}
            {submitting ? "Creating..." : "Create test"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function RunResultDialog({
  run,
  open,
  onOpenChange,
  onRunAgain,
}: {
  run: TestRun | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onRunAgain: () => void;
}) {
  const failingChecks = run?.checks.filter((check) => !check.passed).length ?? 0;

  return (
    <Dialog open={open && Boolean(run)} onOpenChange={onOpenChange}>
      <DialogContent size="lg">
        {run ? (
          <>
            <DialogHeader className="flex items-start justify-between gap-3 pr-10">
              <div className="min-w-0">
                <DialogTitle>{run.testName}</DialogTitle>
                <DialogDescription>
                  {run.agentName ?? run.agentId} · {runTimeLabel(run.completedAt)} · {run.id}
                </DialogDescription>
              </div>
              {run.status === "passed" ? (
                <Badge variant="success" dot>
                  Passed
                </Badge>
              ) : run.status === "error" ? (
                <Badge variant="danger" dot>
                  Error
                </Badge>
              ) : (
                <Badge variant="danger" dot>
                  Failed
                </Badge>
              )}
            </DialogHeader>
            <DialogBody className="max-h-[65vh] space-y-4 overflow-y-auto">
              <p className="break-all text-xs text-muted-foreground">Target: {run.target} · Tools: {run.toolMode} · {run.releaseId ?? "Draft snapshot"}{run.configurationDigest ? ` · Config ${run.configurationDigest.slice(0, 12)}` : ""}</p>
              <div className="grid gap-px overflow-hidden rounded-lg border border-border bg-border sm:grid-cols-3">
                {[
                  { label: "Score", value: `${run.score}%` },
                  { label: "Checks", value: `${run.checks.length - failingChecks}/${run.checks.length}` },
                  { label: "Latency", value: latencyLabel(run.latencyMs) },
                ].map((item) => (
                  <div key={item.label} className="bg-surface px-3 py-2.5">
                    <div className="text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
                      {item.label}
                    </div>
                    <div className="mt-0.5 text-sm font-semibold">{item.value}</div>
                  </div>
                ))}
              </div>

              {run.error ? (
                <div className="flex gap-2 rounded-lg border border-warning/30 bg-warning-soft px-3 py-2.5">
                  <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" />
                  <div>
                    <div className="text-[11px] font-medium text-warning">
                      Evaluation failure
                    </div>
                    <div className="mt-0.5 break-words text-[11px] text-muted-foreground">
                      {run.error}
                    </div>
                  </div>
                </div>
              ) : null}

              <div>
                <div className="mb-2 text-[11px] font-medium text-muted-foreground">
                  Checks
                </div>
                <div className="space-y-1.5">
                  {run.checks.length ? (
                    run.checks.map((check, index) => (
                      <div
                        key={`${check.label}-${index}`}
                        className="flex items-start gap-2.5 rounded-lg border border-border px-3 py-2"
                      >
                        {check.passed ? (
                          <CheckCircle2 className="mt-0.5 size-3.5 shrink-0 text-success" />
                        ) : (
                          <XCircle className="mt-0.5 size-3.5 shrink-0 text-danger" />
                        )}
                        <div className="min-w-0">
                          <div className="text-[11px] font-medium">{check.label}</div>
                          <div className="mt-0.5 text-[10px] leading-relaxed text-muted-foreground">
                            {check.detail}
                          </div>
                        </div>
                      </div>
                    ))
                  ) : (
                    <div className="rounded-lg border border-dashed border-border px-3 py-4 text-center text-[11px] text-muted-foreground">
                      No checks were recorded for this run.
                    </div>
                  )}
                </div>
              </div>

              <div>
                <div className="mb-2 text-[11px] font-medium text-muted-foreground">
                  Transcript
                </div>
                {run.transcript.length ? (
                  <div className="space-y-2">
                    {run.transcript.map((turn, index) => (
                      <div
                        key={`${turn.role}-${index}`}
                        className={cn(
                          "rounded-lg border px-3 py-2",
                          turn.role === "agent"
                            ? "border-border bg-surface-subtle"
                            : turn.role === "tool"
                              ? "border-[#f1e2c4] bg-[#fdf6e9]"
                              : "border-[#dce6fb] bg-[#eef3ff]"
                        )}
                      >
                        <div className="text-[9px] font-medium uppercase tracking-[0.06em] text-subtle-foreground">
                          {turn.role === "agent"
                            ? "Agent"
                            : turn.role === "tool"
                              ? "Tool"
                              : "Caller"}
                        </div>
                        <div className="mt-0.5 text-[11px] leading-relaxed">{turn.text}</div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="rounded-lg border border-dashed border-border px-3 py-4 text-center text-[11px] text-muted-foreground">
                    No transcript was recorded for this run.
                  </div>
                )}
              </div>
            </DialogBody>
            <DialogFooter>
              <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
                Close
              </Button>
              <Button variant="secondary" size="sm" onClick={onRunAgain}>
                <Play className="size-3.5" /> Run again
              </Button>
            </DialogFooter>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

function parseLines(value: string): string[] {
  return value
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
}

function parseList(value: string): string[] {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}
