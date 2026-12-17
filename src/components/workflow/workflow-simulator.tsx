"use client";

import * as React from "react";
import { GitBranch, Plus, Trash2 } from "lucide-react";
import { SavedRoutingTests } from "./saved-routing-tests";
import { Button } from "@/components/ui/button";
import { Input, Textarea } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { listAgentReleases, type PublishedRelease } from "@/lib/agent-publication";
import {
  buildSimulationRequest, simulateSavedWorkflow, simulationErrorMessage, SIMULATION_LIMITS,
  type ScalarInput, type SimulationRequest, type SimulationResult, type SimulationSource, type ToolFixtureInput, type TurnInput,
} from "@/lib/workflow-simulation-client";

const selectStyle = "h-9 w-full min-w-0 rounded-lg border border-border bg-surface px-2 text-xs";
const labelStyle = "block min-w-0 space-y-1 text-xs font-medium";
const makeScalar = (): ScalarInput => ({ kind: "text", value: "" });
const makeTurn = (id: number): TurnInput => ({ id, callerText: "", outcomes: [] });

const statusCopy = {
  end_reached: "Reached an End node",
  input_exhausted: "Fixture turns exhausted",
  transition_limit: "Transition limit reached",
} as const;
const reasonCopy = {
  default: "Default branch",
  always: "Always branch",
  caller_text: "Caller text matched",
  tool_result: "Tool fixture matched",
} as const;
const waitingCopy = {
  awaiting_caller: "Waiting for another caller turn",
  awaiting_tool: "Waiting for a matching current-turn tool fixture",
  completion_not_satisfied: "This step’s completion condition did not match",
  no_matching_branch: "No outgoing branch matched",
} as const;

function ScalarEditor({ scalar, onChange, title }: {
  scalar: ScalarInput; onChange: (value: ScalarInput) => void; title: string;
}) {
  const kindId = React.useId();
  const booleanId = React.useId();
  return <div className="grid gap-2 sm:grid-cols-2">
    <div className={labelStyle}><label className="block" htmlFor={kindId}>{title} type</label>
      <select id={kindId} className={selectStyle} value={scalar.kind} onChange={(event) => {
        const kind = event.target.value as ScalarInput["kind"];
        onChange({ kind, value: kind === "boolean" ? "false" : "" });
      }}>
        <option value="text">Text</option><option value="number">Number</option>
        <option value="boolean">Boolean</option><option value="null">Null</option>
      </select>
    </div>
    {scalar.kind === "boolean" ? (
      <div className={labelStyle}><label className="block" htmlFor={booleanId}>{title} value</label>
        <select id={booleanId} className={selectStyle} value={scalar.value} onChange={(event) => onChange({ ...scalar, value: event.target.value })}>
          <option value="false">False</option><option value="true">True</option>
        </select>
      </div>
    ) : scalar.kind !== "null" ? (
      <label className={labelStyle}><span>{title} value</span>
        <Input value={scalar.value} inputMode={scalar.kind === "number" ? "decimal" : undefined}
          maxLength={scalar.kind === "text" ? SIMULATION_LIMITS.scalarText : 32}
          onChange={(event) => onChange({ ...scalar, value: event.target.value })} />
      </label>
    ) : null}
  </div>;
}

function OutcomeEditor({ outcome, number, onChange, onRemove, nextId }: {
  outcome: ToolFixtureInput; number: number; onChange: (value: ToolFixtureInput) => void;
  onRemove: () => void; nextId: () => number;
}) {
  const statusId = React.useId();
  const shapeId = React.useId();
  return (
    <fieldset className="min-w-0 space-y-2 rounded-lg border border-border bg-surface p-2.5">
      <legend className="px-1 text-xs font-medium">Tool outcome {number}</legend>
      <div className="grid gap-2 sm:grid-cols-2">
        <label className={labelStyle}><span>Tool name</span>
          <Input required value={outcome.tool} maxLength={SIMULATION_LIMITS.toolName} placeholder="check_availability"
            onChange={(event) => onChange({ ...outcome, tool: event.target.value })} />
        </label>
        <div className={labelStyle}><label className="block" htmlFor={statusId}>Tool status</label>
          <select id={statusId} className={selectStyle} value={outcome.status}
            onChange={(event) => onChange({ ...outcome, status: event.target.value as ToolFixtureInput["status"] })}>
            <option value="success">Success</option><option value="error">Error</option>
          </select>
        </div>
      </div>
      <div className={labelStyle}><label className="block" htmlFor={shapeId}>Result shape</label>
        <select id={shapeId} className={selectStyle} value={outcome.shape}
          onChange={(event) => {
            const shape = event.target.value as ToolFixtureInput["shape"];
            const fields = shape === "fields" && !outcome.fields.length
              ? [{ id: nextId(), path: "", scalar: makeScalar() }] : outcome.fields;
            onChange({ ...outcome, shape, fields });
          }}>
          <option value="none">No result (null)</option><option value="scalar">Single value</option>
          <option value="fields">Named fields</option>
        </select>
      </div>
      {outcome.shape === "scalar" && <ScalarEditor title="Result" scalar={outcome.scalar}
        onChange={(scalar) => onChange({ ...outcome, scalar })} />}
      {outcome.shape === "fields" && (
        <div className="space-y-2">
          {outcome.fields.map((field, index) => {
            const update = (next: typeof field) => {
              onChange({ ...outcome, fields: outcome.fields.map((item) => item.id === field.id ? next : item) });
            };
            return <fieldset key={field.id} className="min-w-0 space-y-2 rounded border border-border p-2">
              <legend className="px-1 text-xs">Field {index + 1}</legend>
              <label className={labelStyle}><span>Field path</span>
                <Input required value={field.path} maxLength={100} placeholder="slots.count"
                  onChange={(event) => update({ ...field, path: event.target.value })} />
              </label>
              <ScalarEditor title="Field" scalar={field.scalar} onChange={(scalar) => update({ ...field, scalar })} />
              <Button type="button" size="xs" variant="ghost" aria-label={`Remove field ${index + 1}`}
                onClick={() => onChange({ ...outcome, fields: outcome.fields.filter((item) => item.id !== field.id) })}>
                <Trash2 aria-hidden="true" className="size-3" /> Remove field
              </Button>
            </fieldset>;
          })}
          <Button type="button" size="xs" variant="outline" disabled={outcome.fields.length >= SIMULATION_LIMITS.fields}
            onClick={() => onChange({ ...outcome, fields: [...outcome.fields, { id: nextId(), path: "", scalar: makeScalar() }] })}>
            <Plus aria-hidden="true" className="size-3" /> Add field
          </Button>
        </div>
      )}
      <Button type="button" size="xs" variant="ghost" aria-label={`Remove tool outcome ${number}`} onClick={onRemove}>
        <Trash2 aria-hidden="true" className="size-3" /> Remove outcome
      </Button>
    </fieldset>
  );
}

function SimulationTrace({ result, resultRef }: { result: SimulationResult; resultRef?: React.RefObject<HTMLElement | null> }) {
  return (
    <section ref={resultRef} tabIndex={-1} aria-label="Simulation result"
      className="space-y-3 rounded-lg border border-border bg-surface-subtle p-3 focus-visible:outline focus-visible:outline-2">
      <div>
        <h3 className="text-sm font-semibold">{statusCopy[result.status]}</h3>
        <p className="mt-1 break-all text-xs text-muted-foreground">
          Workflow v{result.schema_version} · {result.source === "saved_draft" ? "Saved draft at run time" : `Release ${result.release_id}`}
        </p>
        <p className="mt-1 break-all font-mono text-xs text-muted-foreground">Graph SHA-256: {result.workflow_digest}</p>
        {result.final_node_id && <p className="mt-1 break-all text-xs">Final node: {result.final_node_id}</p>}
        {result.limit_reason && <p className="mt-1 text-xs">
          {result.limit_reason === "turn_automatic_transition_limit" ? "Automatic transitions exceeded the per-turn limit." : "The workflow reached its total transition limit."}
        </p>}
      </div>
      <ol className="space-y-2">
        {result.turns.map((turn) => {
          const edges = result.transitions.filter((edge) => edge.turn === turn.turn);
          return <li key={turn.turn} className="space-y-1.5 rounded border border-border bg-surface p-2 text-xs">
            <h4 className="font-medium">Turn {turn.turn}</h4>
            <p className="break-all text-muted-foreground">
              {turn.start_node_id ?? "No start node"} → {turn.end_node_id ?? "No end node"}
            </p>
            {turn.active_node_id && turn.active_node_id !== turn.end_node_id && (
              <p className="break-all text-muted-foreground">Active step: {turn.active_node_id}</p>
            )}
            {turn.waiting_reason && <p>{waitingCopy[turn.waiting_reason]}</p>}
            {edges.length ? <ol className="space-y-1">
              {edges.map((edge, index) => <li key={`${edge.edge_id}-${index}`} className="break-all border-l-2 border-border pl-2">
                <p><strong>{edge.edge_id}</strong>: {edge.from_node_id} → {edge.to_node_id}</p>
                <p className="text-muted-foreground">{reasonCopy[edge.reason]}
                  {edge.required_tool_status ? ` · expected ${edge.required_tool_status}` : ""}
                  {edge.automatic ? " · automatic" : ""}
                </p>
              </li>)}
            </ol> : <p className="text-muted-foreground">No edge selected.</p>}
          </li>;
        })}
      </ol>
      <p className="text-xs text-muted-foreground">Some identifiers may be masked. This trace only explains routing with your fixtures, not what an agent would do live.</p>
    </section>
  );
}

type ReleaseChoices =
  | { state: "idle" | "loading" | "error" }
  | { state: "ready"; releases: PublishedRelease[] };
type SourceKind = SimulationSource["kind"];

function releaseLabel(release: PublishedRelease): string {
  const date = new Date(release.created_at);
  const time = Number.isFinite(date.getTime()) ? ` · ${date.toLocaleDateString()}` : "";
  return `${release.label.trim().slice(0, 90) || "Published release"} · ${release.id}${time}`;
}

export function WorkflowSimulator({ agentId, allowed, dirtyDraft, savedDraftUnavailable }: {
  agentId: string; allowed: boolean; dirtyDraft: boolean; savedDraftUnavailable: boolean;
}) {
  const [open, setOpen] = React.useState(false);
  const [sourceKind, setSourceKind] = React.useState<SourceKind>("saved_draft");
  const [releaseId, setReleaseId] = React.useState("");
  const [releaseChoices, setReleaseChoices] = React.useState<ReleaseChoices>({ state: "idle" });
  const [reloadCount, setReloadCount] = React.useState(0);
  const [turns, setTurns] = React.useState<TurnInput[]>([makeTurn(1)]);
  const [completed, setCompleted] = React.useState<{ result: SimulationResult; input: SimulationRequest } | null>(null);
  const result = completed?.result ?? null;
  const [error, setError] = React.useState("");
  const [running, setRunning] = React.useState(false);
  const resultRef = React.useRef<HTMLElement | null>(null);
  const runningRef = React.useRef(false);
  const generation = React.useRef(0);
  const ids = React.useRef(1);
  const sourceControlId = React.useId();
  const releaseControlId = React.useId();
  const nextId = () => ++ids.current;

  React.useEffect(() => {
    if (!allowed || !open || sourceKind !== "published_release") return;
    let active = true;
    setReleaseChoices({ state: "loading" });
    void listAgentReleases(agentId).then((releases) => {
      if (!active) return;
      setReleaseChoices({
        state: "ready",
        releases: releases.filter((release) => release.agent_id === agentId &&
          typeof release.id === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(release.id) &&
          typeof release.label === "string"),
      });
    }).catch(() => {
      if (active) setReleaseChoices({ state: "error" });
    });
    return () => { active = false; };
  }, [agentId, allowed, open, sourceKind, reloadCount]);

  React.useEffect(() => {
    if (open && result) resultRef.current?.focus();
  }, [open, result]);

  if (!allowed) {
    return <Button size="sm" variant="secondary" disabled title="Only workspace owners and admins can simulate routing">
      <GitBranch aria-hidden="true" className="size-3.5" /> Simulate routing
    </Button>;
  }

  function onOpenChange(value: boolean) {
    setOpen(value);
    if (value) return;
    generation.current++;
    // Retire this read-only request. A delayed response must not block or
    // update a new drawer after its fixtures have been discarded.
    runningRef.current = false;
    setRunning(false);
    setSourceKind("saved_draft");
    setReleaseId("");
    setReleaseChoices({ state: "idle" });
    setTurns([makeTurn(nextId())]);
    setCompleted(null);
    setError("");
  }

  function updateTurns(update: (before: TurnInput[]) => TurnInput[]) {
    setTurns(update);
    setCompleted(null);
    setError("");
  }

  function refreshReleases() {
    setReleaseId("");
    setCompleted(null);
    setError("");
    setReloadCount((count) => count + 1);
  }

  const releasePicked = releaseChoices.state === "ready" &&
    releaseChoices.releases.some((release) => release.id === releaseId);
  const source: SimulationSource | null = sourceKind === "saved_draft"
    ? (savedDraftUnavailable ? null : { kind: sourceKind })
    : (releasePicked ? { kind: sourceKind, release_id: releaseId } : null);
  const runDisabled = running || !source;

  async function run(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!allowed || !source || runDisabled || runningRef.current) return;
    const id = generation.current;
    setError("");
    setCompleted(null);
    let input;
    try {
      input = buildSimulationRequest(source, turns);
    } catch (cause) {
      setError(simulationErrorMessage(cause));
      return;
    }
    runningRef.current = true;
    setRunning(true);
    try {
      const result = await simulateSavedWorkflow(agentId, input);
      if (id === generation.current) setCompleted({ result, input });
    } catch (cause) {
      if (id === generation.current) setError(simulationErrorMessage(cause));
    } finally {
      if (id === generation.current) {
        runningRef.current = false;
        setRunning(false);
      }
    }
  }

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetTrigger asChild>
        <Button size="sm" variant="secondary">
          <GitBranch aria-hidden="true" className="size-3.5" /> Simulate routing
        </Button>
      </SheetTrigger>
      <SheetContent className="max-w-[560px]">
        <header className="border-b border-border px-4 py-4 pr-12">
          <SheetTitle className="text-sm font-semibold">Simulate workflow routing</SheetTitle>
          <SheetDescription className="mt-1 text-xs text-muted-foreground">
            Use fictional caller text and tool results to check a saved workflow. This is not Preview or call replay.
            It does not dial, run an agent or tool, or save your editor changes.
          </SheetDescription>
        </header>
        <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
          <form className="space-y-3" onSubmit={(event) => void run(event)}>
            <fieldset disabled={running} className="min-w-0 space-y-3">
              <div className={labelStyle}><label className="block" htmlFor={sourceControlId}>Workflow version</label>
                <select id={sourceControlId} className={selectStyle} value={sourceKind} onChange={(event) => {
                  setSourceKind(event.target.value as SourceKind);
                  setReleaseId(""); setCompleted(null); setError("");
                }}>
                  <option value="saved_draft">Saved draft</option>
                  <option value="published_release">Exact published release</option>
                </select>
              </div>
              {sourceKind === "saved_draft" ? (
                <p className="text-xs text-muted-foreground">
                  {savedDraftUnavailable
                    ? "The last loaded draft has no usable version 2 workflow. Save a version 2 draft separately or select a published release."
                    : dirtyDraft
                      ? "Unsaved editor changes are not included. This runs only the draft already saved on the server."
                      : "This runs the draft already saved on the server at the time of the simulation."}
                </p>
              ) : releaseChoices.state === "ready" ? (
                <div className="space-y-2">
                  {releaseChoices.releases.length ? <div className={labelStyle}><label className="block" htmlFor={releaseControlId}>Published release</label>
                    <select id={releaseControlId} className={selectStyle} required value={releaseId} onChange={(event) => {
                      setReleaseId(event.target.value); setCompleted(null); setError("");
                    }}>
                      <option value="">Choose an exact release</option>
                      {releaseChoices.releases.map((release) => <option key={release.id} value={release.id}>{releaseLabel(release)}</option>)}
                    </select>
                  </div> : <p className="text-xs text-muted-foreground">No published releases are available for this agent.</p>}
                  <Button size="xs" variant="outline" onClick={refreshReleases}>Refresh releases</Button>
                </div>
              ) : releaseChoices.state === "error" ? (
                <div className="space-y-2">
                  <p role="alert" className="text-xs text-danger">Could not load published releases.</p>
                  <Button size="sm" variant="outline" onClick={refreshReleases}>Retry release list</Button>
                </div>
              ) : <p role="status" className="text-xs text-muted-foreground">Loading published releases…</p>}

              {turns.map((turn, index) => {
                const update = (value: TurnInput) => updateTurns((items) => items.map((item) => item.id === turn.id ? value : item));
                return (
                  <fieldset key={turn.id} className="min-w-0 space-y-2 rounded-lg border border-border p-3">
                    <legend className="px-1 text-xs font-semibold">Fixture turn {index + 1}</legend>
                    <label className={labelStyle}><span>Caller text (optional)</span>
                      <Textarea rows={2} maxLength={SIMULATION_LIMITS.callerText} value={turn.callerText}
                        placeholder="I would like to make a booking"
                        onChange={(event) => update({ ...turn, callerText: event.target.value })} />
                    </label>
                    {turn.outcomes.map((outcome, outcomeIndex) => (
                      <OutcomeEditor key={outcome.id} outcome={outcome} number={outcomeIndex + 1} nextId={nextId}
                        onChange={(value) => update({ ...turn, outcomes: turn.outcomes.map((item) => item.id === outcome.id ? value : item) })}
                        onRemove={() => update({ ...turn, outcomes: turn.outcomes.filter((item) => item.id !== outcome.id) })} />
                    ))}
                    <div className="flex flex-wrap gap-2">
                      <Button size="xs" variant="outline" disabled={turn.outcomes.length >= SIMULATION_LIMITS.outcomes}
                        onClick={() => update({ ...turn, outcomes: [...turn.outcomes, {
                          id: nextId(), tool: "", status: "success", shape: "none", scalar: makeScalar(), fields: [],
                        }] })}>
                        <Plus aria-hidden="true" className="size-3" /> Add tool outcome
                      </Button>
                      {turns.length > 1 && <Button size="xs" variant="ghost" aria-label={`Remove turn ${index + 1}`}
                        onClick={() => updateTurns((items) => items.filter((item) => item.id !== turn.id))}>
                        <Trash2 aria-hidden="true" className="size-3" /> Remove turn
                      </Button>}
                    </div>
                    {turn.outcomes.length > 0 && <p className="text-xs text-muted-foreground">
                      Use exact tool names from the selected version. Results are supplied for this turn only.
                    </p>}
                  </fieldset>
                );
              })}
              <Button size="sm" variant="outline" disabled={turns.length >= SIMULATION_LIMITS.turns}
                onClick={() => updateTurns((items) => [...items, makeTurn(nextId())])}>
                <Plus aria-hidden="true" className="size-3.5" /> Add fixture turn
              </Button>
            </fieldset>
            <Button size="sm" type="submit" variant="primary" disabled={runDisabled}>
              {running ? "Simulating…" : "Run simulation"}
            </Button>
            {running && <p role="status" className="text-xs text-muted-foreground">Checking routing against the selected saved version…</p>}
            {error && <p role="alert" className="text-xs text-danger">{error}</p>}
          </form>
          {result && <SimulationTrace result={result} resultRef={resultRef} />}
          {open && <SavedRoutingTests key={agentId} agentId={agentId} source={source} busy={running}
            baseline={completed?.result.status !== "transition_limit" ? completed : null}
            renderTrace={(trace) => <SimulationTrace result={trace} />} />}
        </div>
      </SheetContent>
    </Sheet>
  );
}
