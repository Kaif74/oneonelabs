import type { AuthSession } from "./auth-types";
import { ApiError, request } from "./oneone-api";

export const SIMULATION_LIMITS = {
  turns: 8, outcomes: 6, fields: 12, callerText: 500, scalarText: 240, toolName: 64, bodyBytes: 48 * 1024,
} as const;

type Scalar = string | number | boolean | null;
export type ScalarInput = { kind: "text" | "number" | "boolean" | "null"; value: string };
export type FixtureFieldInput = { id: number; path: string; scalar: ScalarInput };
export type ToolFixtureInput = {
  id: number;
  tool: string;
  status: "success" | "error";
  shape: "none" | "scalar" | "fields";
  scalar: ScalarInput;
  fields: FixtureFieldInput[];
};
export type TurnInput = { id: number; callerText: string; outcomes: ToolFixtureInput[] };

export type SimulationSource =
  | { kind: "saved_draft" }
  | { kind: "published_release"; release_id: string };
export type SimulationRequest = {
  source: SimulationSource;
  turns: Array<{
    caller_text: string;
    tool_outcomes: Array<{ tool: string; status: "success" | "error"; result: Scalar | Record<string, Scalar> }>;
  }>;
};

const WAITING_REASONS = ["awaiting_caller", "awaiting_tool", "completion_not_satisfied", "no_matching_branch"] as const;
const EDGE_REASONS = ["default", "always", "caller_text", "tool_result"] as const;
const STATUSES = ["end_reached", "input_exhausted", "transition_limit"] as const;
const LIMIT_REASONS = ["turn_automatic_transition_limit", "session_transition_limit"] as const;
type WaitReason = typeof WAITING_REASONS[number];
type EdgeReason = typeof EDGE_REASONS[number];
type SimulationStatus = typeof STATUSES[number];
type LimitReason = typeof LIMIT_REASONS[number];
export type SimulationResult = {
  source: SimulationSource["kind"];
  release_id: string | null;
  workflow_digest: string;
  schema_version: 2;
  status: SimulationStatus;
  limit_reason: LimitReason | null;
  final_node_id: string | null;
  turns: Array<{ turn: number; start_node_id: string | null; active_node_id: string | null; end_node_id: string | null; waiting_reason: WaitReason | null }>;
  transitions: Array<{
    turn: number; edge_id: string; from_node_id: string; to_node_id: string;
    reason: EdgeReason; required_tool_status: "success" | "error" | null; automatic: boolean;
  }>;
};

export function canUseWorkflowSimulator(session?: Pick<AuthSession, "authMode" | "role"> | null): boolean {
  return session?.authMode === "session" && (session.role === "owner" || session.role === "admin");
}

const toolName = /^[A-Za-z0-9_-]+$/;
const releaseId = /^[A-Za-z0-9_-]{1,64}$/;
const fieldPath = /^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){0,3}$/;
const traceId = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;
const opaqueTraceId = /^opaque:[0-9a-f]{24}$/;
const longDigits = /[0-9]{8,}/;
const digest = /^[0-9a-f]{64}$/;
const numberText = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/;

export class FixtureInputError extends Error {}

function readScalar(input: ScalarInput, context: string): Scalar {
  switch (input.kind) {
    case "null": return null;
    case "boolean":
      if (input.value === "true") return true;
      if (input.value === "false") return false;
      throw new FixtureInputError(`${context}: choose True or False.`);
    case "number": {
      const value = input.value.trim();
      const numeric = Number(value);
      if (!numberText.test(value) || !Number.isFinite(numeric) || Math.abs(numeric) > 10 ** 12) {
        throw new FixtureInputError(`${context}: enter a finite number from −1 trillion to 1 trillion.`);
      }
      return numeric;
    }
    case "text":
      if (input.value.length > SIMULATION_LIMITS.scalarText) {
        throw new FixtureInputError(`${context}: text must be at most 240 characters.`);
      }
      return input.value;
  }
}

function readResult(fixture: ToolFixtureInput, context: string): Scalar | Record<string, Scalar> {
  if (fixture.shape === "none") return null;
  if (fixture.shape === "scalar") return readScalar(fixture.scalar, context);
  if (!fixture.fields.length || fixture.fields.length > SIMULATION_LIMITS.fields) {
    throw new FixtureInputError(`${context}: add 1–12 result fields.`);
  }
  const seen = new Set<string>();
  const entries = fixture.fields.map((field, index) => {
    const path = field.path.trim();
    if (!fieldPath.test(path) || path.length > 100) {
      throw new FixtureInputError(`${context}, field ${index + 1}: use a path such as slots.count (up to four segments).`);
    }
    if ([...seen].some((previous) => previous === path || previous.startsWith(path + ".") || path.startsWith(previous + "."))) {
      throw new FixtureInputError(`${context}: use unique paths without overlapping parent and child paths.`);
    }
    seen.add(path);
    return [path, readScalar(field.scalar, `${context}, field ${index + 1}`)] as const;
  });
  return Object.fromEntries(entries);
}

export function buildSimulationRequest(source: SimulationSource, turns: TurnInput[]): SimulationRequest {
  if (source.kind === "published_release" && !releaseId.test(source.release_id)) {
    throw new FixtureInputError("Choose an exact published release.");
  }
  if (!turns.length || turns.length > SIMULATION_LIMITS.turns) {
    throw new FixtureInputError("Add 1–8 fixture turns.");
  }
  const body: SimulationRequest = {
    source,
    turns: turns.map((turn, index) => {
      const context = `Turn ${index + 1}`;
      if (turn.callerText.length > SIMULATION_LIMITS.callerText) {
        throw new FixtureInputError(`${context}: caller text must be at most 500 characters.`);
      }
      if (turn.outcomes.length > SIMULATION_LIMITS.outcomes) {
        throw new FixtureInputError(`${context}: add at most six tool outcomes.`);
      }
      return {
        caller_text: turn.callerText,
        tool_outcomes: turn.outcomes.map((fixture, fixtureIndex) => {
          const where = `${context}, tool outcome ${fixtureIndex + 1}`;
          const tool = fixture.tool.trim();
          if (!toolName.test(tool) || tool.length > SIMULATION_LIMITS.toolName) {
            throw new FixtureInputError(`${where}: enter the exact tool name (up to 64 letters, numbers, dashes or underscores).`);
          }
          return { tool, status: fixture.status, result: readResult(fixture, where) };
        }),
      };
    }),
  };
  if (new TextEncoder().encode(JSON.stringify(body)).byteLength > SIMULATION_LIMITS.bodyBytes) {
    throw new FixtureInputError("The fixtures are too large. Remove a few values or turns and try again.");
  }
  return body;
}

function isOneOf<T extends string>(value: unknown, options: readonly T[]): value is T {
  return typeof value === "string" && options.some((option) => option === value);
}

export function isTraceId(value: unknown): value is string {
  return typeof value === "string" &&
    (opaqueTraceId.test(value) || (traceId.test(value) && !longDigits.test(value)));
}

function validNullableTraceId(value: unknown): value is string | null {
  return value === null || isTraceId(value);
}

export function isSimulationResult(value: unknown, source: SimulationSource): value is SimulationResult {
  if (!value || typeof value !== "object") return false;
  const result = value as SimulationResult;
  if (result.source !== source.kind || result.schema_version !== 2 ||
      result.release_id !== (source.kind === "published_release" ? source.release_id : null) ||
      typeof result.workflow_digest !== "string" || !digest.test(result.workflow_digest) ||
      !isOneOf(result.status, STATUSES) || !validNullableTraceId(result.final_node_id) ||
      (result.status === "transition_limit" ? !isOneOf(result.limit_reason, LIMIT_REASONS) : result.limit_reason !== null) ||
      !Array.isArray(result.turns) || !result.turns.length || result.turns.length > SIMULATION_LIMITS.turns ||
      !Array.isArray(result.transitions) || result.transitions.length > 512) return false;
  return result.turns.every((turn, index) => turn && turn.turn === index + 1 &&
    validNullableTraceId(turn.start_node_id) && validNullableTraceId(turn.active_node_id) &&
    validNullableTraceId(turn.end_node_id) &&
    (turn.waiting_reason === null || isOneOf(turn.waiting_reason, WAITING_REASONS))) &&
    result.transitions.every((edge) => edge && Number.isInteger(edge.turn) &&
      edge.turn > 0 && edge.turn <= result.turns.length &&
      isTraceId(edge.edge_id) && isTraceId(edge.from_node_id) && isTraceId(edge.to_node_id) &&
      isOneOf(edge.reason, EDGE_REASONS) && (edge.required_tool_status === null ||
        edge.required_tool_status === "success" || edge.required_tool_status === "error") &&
      typeof edge.automatic === "boolean");
}

export async function simulateSavedWorkflow(agentId: string, body: SimulationRequest): Promise<SimulationResult> {
  const result = await request<unknown>(`/agents/${encodeURIComponent(agentId)}/workflow/simulate`, {
    method: "POST", body, timeoutMs: 12_000,
  });
  if (!isSimulationResult(result, body.source) || result.turns.length > body.turns.length ||
      (result.status === "input_exhausted" && result.turns.length !== body.turns.length)) {
    throw new FixtureInputError("The runtime did not confirm the exact workflow version. Check the selection and run it again.");
  }
  return result;
}

export function simulationErrorMessage(error: unknown): string {
  if (error instanceof FixtureInputError) return error.message;
  if (error instanceof ApiError) {
    // Only fixed product copy is shown; never echo fixture values or raw backend errors.
    switch (error.message) {
      case "A fixture tool is not referenced by the selected workflow":
        return "A fixture tool does not occur in that saved workflow. Use the exact name referenced by the selected version.";
      case "The saved workflow has invalid routing data":
      case "The saved workflow cannot be simulated":
        return "This saved workflow has invalid routing data. Fix and save a draft separately or select a different release.";
      case "A nonempty saved version 2 workflow is required":
      case "A saved version 2 workflow is required":
        return "Choose a saved, nonempty version 2 workflow. The simulator never upgrades or saves a draft.";
      case "This release has no saved workflow":
        return "That release does not contain a saved workflow. Choose another exact release or the saved draft.";
      case "Saved workflow not found":
        return "No saved draft was found. Save a workflow separately before simulating it.";
      case "Published release not found":
        return "That exact release is unavailable. Refresh the release list and select a release again.";
    }
    if (error.status === 401 || error.status === 403) return "Only signed-in workspace owners and admins can simulate routing.";
    if (error.status === 404 || error.status === 405) return "The routing simulator isn’t available here. Refresh the page or ask a workspace admin.";
    if (error.status === 408) return "The runtime timed out before receiving the fixtures. Try again.";
    if (error.status === 413) return "The fixtures are too large. Reduce the data and try again.";
    if (error.status === 429) return "Too many simulations are running. Try again in a moment.";
    if (error.status === 422) return "The runtime rejected the simulation. Check the fixture format and selected workflow.";
  }
  return "Could not run the routing simulation. Check your connection and try again.";
}
