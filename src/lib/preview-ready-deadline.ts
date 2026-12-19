export const PREVIEW_SETUP_MS = 20_000;

const TEXT_READY_MS = 8_000;
// The runtime permits up to 10 seconds per speech socket open. Leave room
// for the browser handshake and runtime checks to finish or report an error.
const VOICE_READY_MS = 15_000;

type PreviewTimers = {
  audio: boolean;
  startupTimer?: number;
  readyTimer?: number;
};

type Clock = {
  clearTimeout(timer?: number): void;
  setTimeout(callback: () => void, delay: number): number;
};

export function armPreviewReadyDeadline(
  attempt: PreviewTimers,
  stage: "ticket" | "socket",
  clock: Clock,
  onTimeout: () => void,
) {
  if (stage !== (attempt.audio ? "socket" : "ticket") || attempt.readyTimer !== undefined) return;
  if (attempt.audio) {
    // The ticket is separately bounded by the HTTP timeout and setup timer.
    // A caller who spent time granting mic permission still gets the full
    // connection window once the voice socket is created.
    clock.clearTimeout(attempt.startupTimer);
    attempt.startupTimer = undefined;
  }
  attempt.readyTimer = clock.setTimeout(onTimeout, attempt.audio ? VOICE_READY_MS : TEXT_READY_MS);
}
