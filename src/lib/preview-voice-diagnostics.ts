// Diagnostic data is a closed vocabulary. Never display/retain the socket's
// reason, runtime detail, provider payload, ticket or session URL here.
const causes = {
  stt_failed: "A speech recognition request failed. Check the speech connection.",
  tts_failed: "A voice synthesis request failed. Check the speech connection.",
  turn_failed: "The agent could not generate its reply. Check the model connection.",
  speech_connection_failed: "The voice runtime could not use its speech connection. Check the assigned speech provider.",
  audio_pipeline_failed: "The local audio pipeline could not start. Check the local voice setup.",
  capacity: "Voice capacity is unavailable. Try again shortly.",
  worker_unavailable: "The voice worker is unavailable. Check the worker before retrying.",
  audio_disabled: "Browser voice is disabled for this installation.",
  llm_missing: "Assign a model connection to this agent.",
  llm_unavailable: "The assigned model connection is unavailable.",
  llm_unconfigured: "No model provider is configured for this agent.",
  speech_missing: "Assign a speech connection or enable the local audio fallback.",
  speech_unavailable: "The assigned speech connection is unavailable.",
} as const;
export type VoiceCause = keyof typeof causes;

// Older workers (including the private worker protocol) send fixed messages
// rather than codes. Match whole known constants only, never echo free text.
const legacy = new Map<string, VoiceCause>([
  ["Voice connection failed; check the assigned providers", "speech_connection_failed"],
  ["Agent turn failed; check provider connections", "turn_failed"],
  ["Speech recognition failed", "stt_failed"],
  ["Speech synthesis failed", "tts_failed"],
  ["The assigned speech connection is unavailable", "speech_unavailable"],
  ["Voice worker disconnected", "worker_unavailable"],
  ["Voice worker is unavailable", "worker_unavailable"],
  ["Voice workers are not configured", "worker_unavailable"],
  ["No voice worker capacity is available", "capacity"],
  ["Voice capacity reached for this workspace", "capacity"],
  ["Voice capacity reached for this installation", "capacity"],
  ["Voice capacity service is unavailable", "capacity"],
]);
export function voiceCause(code: unknown, detail?: unknown): VoiceCause | undefined {
  if (typeof code === "string" && Object.hasOwn(causes, code)) return code as VoiceCause;
  return typeof detail === "string" ? legacy.get(detail) : undefined;
}
export function causeText(cause: VoiceCause) { return causes[cause]; }
export function closeHint(code: number | undefined) {
  switch (code) {
    case 4401: return "Start a new preview to renew its connection.";
    case 4403: return "The runtime declined the connection. Check preview access and voice setup.";
    case 4404: return "The session was not found. Start a new preview.";
    case 4429: case 1013: return "The voice service could not accept the connection. Try again shortly.";
    case 1011: return "The voice runtime reported an internal error. Check the local runtime.";
    default: return undefined;
  }
}

export function voiceEngineLabel(provider: string) {
  if (provider === "ffmpeg-whisper") return "local Whisper";
  if (provider === "ffmpeg-flite") return "local Flite";
  if (provider === "deepgram-flux" || provider === "deepgram-flux-general-en" || provider === "deepgram-flux-general-multi") return "Deepgram Flux";
  if (provider === "deepgram-aura-2") return "Deepgram Aura 2";
  if (provider === "elevenlabs") return "ElevenLabs Flash v2.5";
  if (provider === "deepgram-nova-3" || provider.startsWith("deepgram-nova-3-")) return "Deepgram Nova 3";
  if (provider === "deepgram-nova-2" || provider.startsWith("deepgram-nova-2-")) return "Deepgram Nova 2";
  return "unidentified engine";
}
