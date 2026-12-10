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

/** Bounded, enumerated fields recorded for one `playback.summary`. */
export interface PlaybackSummaryDetail {
  engine: string;
  status: string;
  timingSource: string;
  underruns: number;
  underrunMs: number;
  queueDepthSamples: number;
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

/**
 * Record one playback summary, copying only the enumerated fields. The caller's
 * object is never spread, so hostile extra keys can never reach the timeline.
 */
export function recordPlaybackSummary(summary: {
  playbackId: string;
  turnId: string | null;
  timingSource: string;
  engine: string;
  status: string;
  underruns: number;
  underrunMs: number;
  queueDepthSamples: number;
}): void {
  const detail: PlaybackSummaryDetail = {
    engine: summary.engine,
    status: summary.status,
    timingSource: summary.timingSource,
    underruns: summary.underruns,
    underrunMs: summary.underrunMs,
    queueDepthSamples: summary.queueDepthSamples,
  };
  recordVoiceEvent("playback.summary", {
    playbackId: summary.playbackId,
    turnId: summary.turnId ?? undefined,
    detail,
  });
}

export function clearVoiceTimeline() {
  entries.length = 0;
  publish();
}
