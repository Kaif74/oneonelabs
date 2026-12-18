"use client";

import * as React from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  createRoutingTest, deleteRoutingTest, isRoutingTerminalStatus, listRoutingTests, runRoutingTest,
  routingTestErrorMessage, type RoutingTerminalStatus, type RoutingTest, type RoutingTestRun,
} from "@/lib/workflow-routing-tests-client";
import type { SimulationRequest, SimulationResult, SimulationSource } from "@/lib/workflow-simulation-client";

type Baseline = { input: SimulationRequest; result: SimulationResult };

const terminalLabel: Record<RoutingTerminalStatus, string> = {
  end_reached: "Reached an End node",
  input_exhausted: "Still waiting when the fixture ended",
};

function formatDivergence(divergence: NonNullable<RoutingTestRun["first_divergence"]>): string {
  if (divergence.edge_index === null) {
    return `Final node: expected ${divergence.expected_end_node_id ?? "none"}, got ${divergence.actual_end_node_id ?? "none"}.`;
  }
  const describe = (step: typeof divergence.expected_transition) => step
    ? `${step.edge_id} (turn ${step.turn}, ${step.from_node_id} → ${step.to_node_id})` : "no further branch";
  return `Transition ${divergence.edge_index + 1}: expected ${describe(divergence.expected_transition)}, got ${describe(divergence.actual_transition)}.`;
}

export function SavedRoutingTests({ agentId, baseline, source, busy, renderTrace }: {
  agentId: string;
  baseline: Baseline | null;
  source: SimulationSource | null;
  busy: boolean;
  renderTrace: (result: SimulationResult) => React.ReactNode;
}) {
  const [tests, setTests] = React.useState<RoutingTest[] | null>(null);
  const [fetchError, setFetchError] = React.useState("");
  const [error, setError] = React.useState("");
  const [version, reload] = React.useReducer((count: number) => count + 1, 0);
  const [name, setName] = React.useState("");
  const [terminalOutcome, setTerminalOutcome] = React.useState<RoutingTerminalStatus | "">("");
  const [selection, setSelection] = React.useState("");
  const [pending, setPending] = React.useState(false);
  const [notice, setNotice] = React.useState("");
  const [confirmDelete, setConfirmDelete] = React.useState(false);
  const [lastRun, setLastRun] = React.useState<{ id: string; sourceKey: string; result: RoutingTestRun } | null>(null);
  const inFlight = React.useRef(false);
  const nameId = React.useId();
  const outcomeId = React.useId();
  const titleRef = React.useRef<HTMLHeadingElement | null>(null);
  const selectRef = React.useRef<HTMLSelectElement | null>(null);
  const selectId = React.useId();
  const sourceKey = source?.kind === "published_release" ? `published:${source.release_id}` : source?.kind;
  const activeRun = lastRun?.id === selection && lastRun.sourceKey === sourceKey ? lastRun.result : null;
  const selectedTest = tests?.find((test) => test.id === selection);
  const expectedOutcome = selectedTest?.expected_terminal_status;

  React.useEffect(() => {
    let active = true;
    void listRoutingTests(agentId).then((data) => {
      if (!active) return;
      setTests(data);
      setFetchError("");
    }).catch((cause) => {
      if (active) setFetchError(routingTestErrorMessage(cause, "load"));
    });
    return () => { active = false; };
  }, [agentId, version]);

  async function act(operation: "save" | "run" | "delete") {
    if (inFlight.current || busy) return;
    inFlight.current = true;
    setPending(true);
    setError("");
    setNotice("");
    try {
      if (operation === "save" && baseline && name.trim()) {
        const saved = await createRoutingTest(agentId, {
          name: name.trim(),
          turns: baseline.input.turns,
          expected_transitions: baseline.result.transitions.map(({ turn, edge_id, from_node_id, to_node_id }) => ({
            turn, edge_id, from_node_id, to_node_id,
          })),
          expected_end_node_id: baseline.result.final_node_id,
          ...(terminalOutcome ? { expected_terminal_status: terminalOutcome } : {}),
        });
        setName("");
        setTerminalOutcome("");
        setTests((current) => [saved, ...(current ?? []).filter((test) => test.id !== saved.id)]);
        setSelection(saved.id);
        setConfirmDelete(false);
        setLastRun(null);
        setNotice("Routing test saved.");
        requestAnimationFrame(() => selectRef.current?.focus());
      } else if (operation === "run" && source && sourceKey && selection) {
        setLastRun(null);
        const result = await runRoutingTest(agentId, selection, source);
        setLastRun({ id: selection, sourceKey, result });
      } else if (operation === "delete" && selection && confirmDelete) {
        await deleteRoutingTest(agentId, selection);
        setTests((current) => current?.filter((test) => test.id !== selection) ?? []);
        setSelection("");
        setConfirmDelete(false);
        setLastRun(null);
        setNotice("Routing test deleted.");
        requestAnimationFrame(() => titleRef.current?.focus());
      }
    } catch (cause) {
      setError(routingTestErrorMessage(cause, operation));
    } finally {
      inFlight.current = false;
      setPending(false);
    }
  }

  return <section aria-label="Saved routing tests" className="space-y-3 rounded-lg border border-border bg-surface p-3">
    <div>
      <h3 ref={titleRef} tabIndex={-1} className="text-sm font-semibold">Saved routing tests</h3>
      <p className="mt-1 text-xs text-muted-foreground">
        Save a simulation’s fixture turns, branch order and final node as the expected route.
        You can also check whether it finished or was still waiting. Use fictional data only: fixtures are stored in this workspace.
      </p>
    </div>
    {fetchError ? <div className="space-y-2">
      <p role="alert" className="text-xs text-danger">{fetchError}</p>
      <Button size="xs" variant="outline" onClick={() => { setFetchError(""); reload(); }}>Retry saved tests</Button>
    </div> : !tests ? <p role="status" className="text-xs text-muted-foreground">Loading saved routing tests…</p> : <>
      {baseline ? <form className="space-y-2" onSubmit={(event) => { event.preventDefault(); void act("save"); }}>
        <label htmlFor={nameId} className="block text-xs font-medium">Test name</label>
        <Input id={nameId} value={name} maxLength={80} required disabled={pending || busy}
          onChange={(event) => setName(event.target.value)} placeholder="Urgent caller before routine booking" />
        <label htmlFor={outcomeId} className="block text-xs font-medium">Expected terminal outcome (optional)</label>
        <select id={outcomeId} className="h-9 w-full min-w-0 rounded-lg border border-border bg-surface px-2 text-xs"
          value={terminalOutcome} disabled={pending || busy}
          onChange={(event) => {
            const next = event.target.value;
            setTerminalOutcome(isRoutingTerminalStatus(next) ? next : "");
          }}>
          <option value="">Don’t check the outcome</option>
          <option value="end_reached">{terminalLabel.end_reached}</option>
          <option value="input_exhausted">{terminalLabel.input_exhausted}</option>
        </select>
        {isRoutingTerminalStatus(baseline.result.status) &&
          <p className="text-xs text-muted-foreground">Simulation outcome: {terminalLabel[baseline.result.status]}.</p>}
        <Button size="xs" type="submit" variant="outline" disabled={pending || busy || !name.trim()}>Save expected route</Button>
      </form> : <p className="text-xs text-muted-foreground">Run a simulation and review its route before saving it as a test.</p>}
      {tests.length ? <div className="space-y-2">
        <label htmlFor={selectId} className="block text-xs font-medium">Saved routing test</label>
        <select ref={selectRef} id={selectId} className="h-9 w-full min-w-0 rounded-lg border border-border bg-surface px-2 text-xs"
          value={selection} disabled={pending || busy}
          onChange={(event) => { setSelection(event.target.value); setConfirmDelete(false); setLastRun(null); setNotice(""); setError(""); }}>
          <option value="">Choose a saved test</option>
          {tests.map((test) => <option key={test.id} value={test.id}>{test.name}</option>)}
        </select>
        {selectedTest && <p className="text-xs text-muted-foreground">
          Expected terminal outcome: {expectedOutcome ? terminalLabel[expectedOutcome] : "Not checked"}
        </p>}
        <div className="flex flex-wrap gap-2">
          <Button size="xs" variant="primary" disabled={pending || busy || !selection || !source}
            onClick={() => void act("run")}>Run saved test</Button>
          {confirmDelete ? <>
            <Button size="xs" variant="outline" autoFocus disabled={pending || busy} onClick={() => void act("delete")}>Confirm delete test</Button>
            <Button size="xs" variant="ghost" disabled={pending || busy} onClick={() => { setConfirmDelete(false); selectRef.current?.focus(); }}>Cancel</Button>
          </> : <Button size="xs" variant="ghost" disabled={pending || busy || !selection}
            onClick={() => setConfirmDelete(true)}>Delete test</Button>}
        </div>
        <p className="text-xs text-muted-foreground">Uses the workflow version selected above and the stored fixtures, not the fixture editor.</p>
      </div> : <p className="text-xs text-muted-foreground">No saved routing tests yet.</p>}
    </>}
    {pending && <p role="status" className="text-xs text-muted-foreground">Working on the saved routing test…</p>}
    {notice && <p role="status" className="text-xs">{notice}</p>}
    {error && <p role="alert" className="text-xs text-danger">{error}</p>}
    {activeRun && <><div role="status" className="space-y-1 rounded border border-border bg-surface-subtle p-2 text-xs">
      <p className="font-medium">{activeRun.simulation.status === "transition_limit"
        ? "Inconclusive: transition limit reached"
        : activeRun.passed ? (expectedOutcome ? "Passed: route and outcome matched" : "Passed: route matched")
        : activeRun.terminal_mismatch ? "Failed: terminal outcome changed" : "Failed: route changed"}</p>
      {activeRun.first_divergence && <p className="break-all">{formatDivergence(activeRun.first_divergence)}</p>}
      {activeRun.terminal_mismatch && <p>
        Expected: {terminalLabel[activeRun.terminal_mismatch.expected]}.
        Actual: {terminalLabel[activeRun.terminal_mismatch.actual]}.
      </p>}
      <p className="break-all">Actual final node: {activeRun.simulation.final_node_id ?? "none"}</p>
      <p className="break-all text-muted-foreground">
        {activeRun.simulation.source === "saved_draft" ? "Saved draft at run time" : `Release ${activeRun.simulation.release_id}`}
      </p>
      <p className="break-all font-mono text-muted-foreground">Graph SHA-256: {activeRun.simulation.workflow_digest}</p>
    </div>
      <details className="space-y-2">
        <summary className="cursor-pointer text-xs font-medium">See actual route</summary>
        {renderTrace(activeRun.simulation)}
      </details>
    </>}
  </section>;
}
