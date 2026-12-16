type StepConfig = Record<string, unknown>;

const INSTRUCTION_KEYS = ["instructions", "prompt", "message", "description"] as const;
const TOOL_KEYS = ["tool", "name"] as const;

// Match workflow_engine._config_text: use the first nonblank string.
function firstText(config: StepConfig, keys: readonly string[]) {
  for (const key of keys) {
    const value = config[key];
    if (typeof value === "string" && value.trim()) return value;
  }
  return "";
}

function writeText(config: StepConfig, keys: readonly string[], value: string): StepConfig {
  const [canonical, ...aliases] = keys;
  const next = { ...config };
  if (value.length) next[canonical] = value;
  else delete next[canonical];
  if (!value.trim()) {
    // If the value is cleared, a legacy text alias would otherwise silently
    // become the runtime value. Leave opaque/non-text config alone.
    for (const key of aliases) {
      if (typeof next[key] === "string" && next[key].trim()) delete next[key];
    }
  }
  return next;
}

export function readWorkflowStepInstructions(config: StepConfig) {
  // Preserve whitespace as typed when it has no runtime instruction.
  return firstText(config, INSTRUCTION_KEYS) ||
    (typeof config.instructions === "string" ? config.instructions : "");
}

export function writeWorkflowStepInstructions(config: StepConfig, value: string) {
  return writeText(config, INSTRUCTION_KEYS, value);
}

export function readWorkflowStepTool(config: StepConfig) {
  return firstText(config, TOOL_KEYS).trim();
}

export function writeWorkflowStepTool(config: StepConfig, value: string) {
  return writeText(config, TOOL_KEYS, value);
}

export function isWorkflowStepInstructionKey(key: string) {
  return INSTRUCTION_KEYS.some((alias) => alias === key);
}

type SaveTicket = Readonly<{ revision: number }>;
type SaveOutcome = "current" | "edited" | "superseded";

export function createWorkflowDraftTracker() {
  let generation = 0;
  let revision = 0;
  let inFlight: SaveTicket | null = null;

  return {
    reset() {
      revision = 0;
      inFlight = null;
      return ++generation;
    },
    isGeneration(current: number) {
      return generation === current;
    },
    edit() {
      revision += 1;
    },
    beginSave(): SaveTicket | null {
      if (inFlight) return null;
      inFlight = { revision };
      return inFlight;
    },
    finishSave(ticket: SaveTicket): SaveOutcome {
      if (ticket !== inFlight) return "superseded";
      inFlight = null;
      return ticket.revision === revision ? "current" : "edited";
    },
  };
}

