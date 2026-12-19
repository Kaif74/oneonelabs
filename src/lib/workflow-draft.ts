type StepConfig = Record<string, unknown>;

const INSTRUCTION_KEYS = ["instructions", "prompt", "message", "description"] as const;
const TOOL_KEYS = ["tool", "name"] as const;

function isTextValue(value: unknown) {
  return typeof value === "string" || (typeof value === "number" && Number.isFinite(value));
}

// Workflow runtime accepts nonblank strings and numeric legacy values. An
// opaque object or boolean is preserved but is not a source of guidance.
function firstText(config: StepConfig, keys: readonly string[]) {
  for (const key of keys) {
    const value = config[key];
    if (isTextValue(value) && String(value).trim()) return String(value);
  }
  return "";
}

function writeText(config: StepConfig, keys: readonly string[], value: string): StepConfig {
  const [canonical, ...aliases] = keys;
  const next = { ...config };
  if (value.trim() || (value.length && (next[canonical] === undefined || isTextValue(next[canonical])))) {
    next[canonical] = value;
  } else if (isTextValue(next[canonical])) {
    delete next[canonical];
  }
  if (!value.trim()) {
    // If the value is cleared, a legacy text alias would otherwise silently
    // become the runtime value. Leave opaque/non-text config alone.
    for (const key of aliases) {
      const alias = next[key];
      if (isTextValue(alias) && String(alias).trim()) delete next[key];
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

export type WorkflowDraftState<T> = Readonly<{
  workflow: T | null;
  loading: boolean;
  saving: boolean;
  dirty: boolean;
  error: { kind: "load" | "save" | "conflict"; message: string } | null;
}>;

type DraftValue = { nodes: unknown[]; edges: unknown[] };
type DraftSaveResult<T> =
  | { kind: "saved" | "edited"; workflow: T }
  | { kind: "failed"; message: string }
  | { kind: "conflict"; message: string }
  | { kind: "ignored" };

const INITIAL_DRAFT = Object.freeze({
  workflow: null,
  loading: true,
  saving: false,
  dirty: false,
  error: null,
});

export function createWorkflowEditor<T extends DraftValue>(onStateChange = () => {}) {
  let state: WorkflowDraftState<T> = INITIAL_DRAFT;
  const tracker = createWorkflowDraftTracker();
  const listeners = new Set<() => void>();

  function publish(next: WorkflowDraftState<T>) {
    state = next;
    onStateChange();
    for (const listener of listeners) listener();
  }

  return {
    getSnapshot: () => state,
    getServerSnapshot: (): WorkflowDraftState<T> => INITIAL_DRAFT,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    canEvict: () => !listeners.size && !state.dirty && !state.saving,
    async load(read: () => Promise<T>) {
      if (state.dirty || state.saving) return;
      const generation = tracker.reset();
      publish({ ...INITIAL_DRAFT, loading: true });
      try {
        const workflow = await read();
        if (tracker.isGeneration(generation)) {
          publish({ ...INITIAL_DRAFT, workflow, loading: false });
        }
      } catch (cause) {
        if (!tracker.isGeneration(generation)) return;
        publish({
          ...INITIAL_DRAFT,
          loading: false,
          error: {
            kind: "load",
            message: cause instanceof Error ? cause.message : "Could not load the workflow.",
          },
        });
      }
    },
    edit(update: (workflow: T) => T) {
      if (state.loading || !state.workflow) return;
      tracker.edit();
      publish({ ...state, workflow: update(state.workflow), dirty: true });
    },
    async discardConflict(read: () => Promise<T>) {
      const draft = state.workflow;
      if (!draft || state.error?.kind !== "conflict" || state.saving) return false;
      const latest = await read();
      // A failed or superseded read must not erase unsaved edits.
      if (state.workflow !== draft || state.error?.kind !== "conflict") return false;
      tracker.reset();
      publish({ ...INITIAL_DRAFT, workflow: latest, loading: false });
      return true;
    },
    async save(
      write: (workflow: T) => Promise<T>,
      isConflict: (cause: unknown) => boolean = () => false,
    ): Promise<DraftSaveResult<T>> {
      if (!state.workflow || !state.dirty || state.loading || state.error?.kind === "conflict") {
        return { kind: "ignored" };
      }
      const ticket = tracker.beginSave();
      if (!ticket) return { kind: "ignored" };
      const draft = state.workflow;
      publish({ ...state, saving: true });

      let response: { workflow: T } | { message: string; conflict: boolean };
      try {
        response = { workflow: await write(draft) };
      } catch (cause) {
        response = {
          message: cause instanceof Error ? cause.message : "Check the API connection.",
          conflict: isConflict(cause),
        };
      }

      const outcome = tracker.finishSave(ticket);
      if (outcome === "superseded") return { kind: "ignored" };
      if ("message" in response) {
        publish({
          ...state,
          saving: false,
          error: { kind: response.conflict ? "conflict" : "save", message: response.message },
        });
        return response.conflict
          ? { kind: "conflict", message: response.message }
          : { kind: "failed", message: response.message };
      }

      const { workflow } = response;
      if (outcome === "edited" && state.workflow) {
        // The saved validation belongs to the older PUT. Keep the newest local
        // graph (including both node and edge edits) while updating that metadata.
        publish({
          ...state,
          workflow: { ...workflow, nodes: state.workflow.nodes, edges: state.workflow.edges },
          saving: false,
          error: null,
        });
        return { kind: "edited", workflow };
      }

      publish({ ...INITIAL_DRAFT, workflow, loading: false });
      return { kind: "saved", workflow };
    },
  };
}

// Memory only, scoped by authenticated user + workspace + agent. Keeping the
// editor object through soft navigation also keeps one PUT owner per draft.
const editors = new Map<string, ReturnType<typeof createWorkflowEditor<DraftValue>>>();
let unloadListenerInstalled = false;

function handleBeforeUnload(event: BeforeUnloadEvent) {
  event.preventDefault();
  event.returnValue = true;
}

function refreshUnloadListener() {
  if (typeof window === "undefined") return;
  const pending = [...editors.values()].some((editor) => {
    const { dirty, saving } = editor.getSnapshot();
    return dirty || saving;
  });
  if (pending === unloadListenerInstalled) return;
  unloadListenerInstalled = pending;
  if (pending) window.addEventListener("beforeunload", handleBeforeUnload);
  else window.removeEventListener("beforeunload", handleBeforeUnload);
}

export function workflowEditorFor<T extends DraftValue>(scope?: string) {
  if (!scope || typeof window === "undefined") return createWorkflowEditor<T>();
  const existing = editors.get(scope);
  if (existing) return existing as unknown as ReturnType<typeof createWorkflowEditor<T>>;
  for (const [key, editor] of editors) {
    if (editor.canEvict()) editors.delete(key);
  }
  const editor = createWorkflowEditor<T>(refreshUnloadListener);
  editors.set(scope, editor as unknown as ReturnType<typeof createWorkflowEditor<DraftValue>>);
  return editor;
}
