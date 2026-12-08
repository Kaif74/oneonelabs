"use client";

/**
 * Bounded browser timeline for voice qualification.
 *
 * Entries use `performance.now()` so they share one monotonic clock with the
 * playback player. The timeline is exposed on `window.__oneoneVoiceTimeline`
 * for an automated browser harness; it is deliberately small and never sent to
 * the server.
 */

export interface VoiceTimelineEntry {
  type: string;
  at: number;
  turnId?: string;
  playbackId?: string;
  detail?: Record<string, unknown>;
}

const MAX_ENTRIES = 512;
const entries: VoiceTimelineEntry[] = [];

function publish() {
  if (typeof window === "undefined") return;
  (window as Window & { __oneoneVoiceTimeline?: VoiceTimelineEntry[] }).__oneoneVoiceTimeline =
    entries;
}

export function recordVoiceEvent(
  type: string,
  meta: Omit<VoiceTimelineEntry, "type" | "at"> = {}
) {
  entries.push({ type, at: performance.now(), ...meta });
  if (entries.length > MAX_ENTRIES) entries.splice(0, entries.length - MAX_ENTRIES);
  publish();
}

export function voiceTimeline(): readonly VoiceTimelineEntry[] {
  return entries;
}

export function clearVoiceTimeline() {
  entries.length = 0;
  publish();
}
