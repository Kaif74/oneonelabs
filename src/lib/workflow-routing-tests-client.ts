import { ApiError, request } from "./oneone-api";
import {
  FixtureInputError, isSimulationResult, isTraceId,
  type SimulationRequest, type SimulationResult, type SimulationSource,
} from "./workflow-simulation-client";

type RouteStep = Pick<SimulationResult["transitions"][number], "turn" | "edge_id" | "from_node_id" | "to_node_id">;

export type RoutingTerminalStatus = "end_reached" | "input_exhausted";

export function isRoutingTerminalStatus(value: unknown): value is RoutingTerminalStatus {
  return value === "end_reached" || value === "input_exhausted";
}

type StoredInput = {
  name: string;
  turns: SimulationRequest["turns"];
  expected_transitions: RouteStep[];
  expected_end_node_id: string | null;
  expected_terminal_status?: RoutingTerminalStatus;
};

export type RoutingTest = {
  id: string;
  name: string;
  expected_terminal_status?: RoutingTerminalStatus;
};

export type RoutingTestRun = {
  passed: boolean;
  simulation: SimulationResult;
  terminal_mismatch?: { expected: RoutingTerminalStatus; actual: RoutingTerminalStatus };
  first_divergence: null | {
    edge_index: number | null;
    expected_edge_id: string | null;
    actual_edge_id: string | null;
    expected_end_node_id: string | null;
    actual_end_node_id: string | null;
    expected_transition: RouteStep | null;
    actual_transition: RouteStep | null;
  };
};

function path(agentId: string, testId?: string) {
  return `/agents/${encodeURIComponent(agentId)}/workflow/routing-tests${testId ? "/" + encodeURIComponent(testId) : ""}`;
}

function routingTest(value: unknown): RoutingTest {
  if (!value || typeof value !== "object") throw new FixtureInputError("The runtime returned an invalid saved routing test.");
  const test = value as RoutingTest;
  const outcome = test.expected_terminal_status;
  if (typeof test.id !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(test.id) ||
      typeof test.name !== "string" || !test.name.trim() || test.name.length > 80 ||
      (outcome !== undefined && !isRoutingTerminalStatus(outcome))) {
    throw new FixtureInputError("The runtime returned an invalid saved routing test.");
  }
  // Keep only data required by the list. Stored fixtures are never echoed in this panel.
  return { id: test.id, name: test.name, ...(outcome ? { expected_terminal_status: outcome } : {}) };
}

export async function listRoutingTests(agentId: string): Promise<RoutingTest[]> {
  const value = await request<unknown>(path(agentId), { timeoutMs: 12_000 });
  if (!Array.isArray(value)) throw new FixtureInputError("The runtime returned an invalid saved routing test list.");
  return value.map(routingTest);
}

export async function createRoutingTest(agentId: string, input: StoredInput): Promise<RoutingTest> {
  return routingTest(await request<unknown>(path(agentId), { method: "POST", body: input, timeoutMs: 12_000 }));
}

export async function deleteRoutingTest(agentId: string, testId: string): Promise<void> {
  await request<unknown>(path(agentId, testId), { method: "DELETE", timeoutMs: 12_000 });
}

const nullableTraceId = (id: unknown) => id === null || isTraceId(id);

function isNullableRouteStep(value: unknown): value is RouteStep | null {
  if (value === null) return true;
  if (!value || typeof value !== "object") return false;
  const step = value as RouteStep;
  return Number.isInteger(step.turn) && step.turn >= 1 && step.turn <= 8 &&
    isTraceId(step.edge_id) && isTraceId(step.from_node_id) && isTraceId(step.to_node_id);
}

export async function runRoutingTest(agentId: string, testId: string, source: SimulationSource): Promise<RoutingTestRun> {
  const value = await request<unknown>(path(agentId, testId) + "/run", {
    method: "POST", body: { source }, timeoutMs: 12_000,
  });
  if (!value || typeof value !== "object") throw new FixtureInputError("The runtime returned an invalid saved routing test run.");
  const run = value as RoutingTestRun;
  const diff = run.first_divergence;
  const outcome = run.terminal_mismatch;
  if (typeof run.passed !== "boolean" || !isSimulationResult(run.simulation, source) ||
      (diff !== null && (!diff || typeof diff !== "object" ||
        (diff.edge_index !== null && (!Number.isInteger(diff.edge_index) || diff.edge_index < 0 || diff.edge_index > 512)) ||
        !nullableTraceId(diff.expected_edge_id) || !nullableTraceId(diff.actual_edge_id) ||
        !nullableTraceId(diff.expected_end_node_id) || !nullableTraceId(diff.actual_end_node_id) ||
        !isNullableRouteStep(diff.expected_transition) || !isNullableRouteStep(diff.actual_transition))) ||
      (outcome !== undefined && (
        !outcome || typeof outcome !== "object" ||
        !isRoutingTerminalStatus(outcome.expected) || !isRoutingTerminalStatus(outcome.actual) ||
        outcome.expected === outcome.actual || outcome.actual !== run.simulation.status || diff !== null
      )) ||
      (run.passed && (diff !== null || outcome !== undefined))) {
    throw new FixtureInputError("The runtime did not confirm the test result for the selected workflow version.");
  }
  return run;
}

export function routingTestErrorMessage(error: unknown, action: "load" | "save" | "run" | "delete"): string {
  if (error instanceof FixtureInputError) return error.message;
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) return "Only signed-in workspace owners and admins can use saved routing tests.";
    if (error.status === 404 || error.status === 405) return "The saved test or workflow version is unavailable. Reopen the simulator and try again.";
    if (error.status === 408) return "The request timed out. Reopen the simulator to check the latest saved tests before retrying.";
    if (error.status === 409) return "The saved test could not be changed. Reopen the simulator and check the saved tests.";
    if (error.status === 413) return "The fixtures are too large. Remove a few values or turns and try again.";
    if (action === "run" && error.status === 422 && error.message === "A fixture tool is not referenced by the selected workflow") {
      return "This workflow version no longer references a tool used by the saved fixtures. Choose a compatible version or save a new test with updated fixtures.";
    }
    if (error.status === 422) return "The runtime rejected the test. Check the fixture format and selected workflow.";
  }
  return `Could not ${action} the saved routing ${action === "load" ? "tests" : "test"}. Check your connection and try again.`;
}
