export type RuntimeProvider = "local" | "openai-compatible";
export type RuntimeSessionStatus = "active" | "ended";
export type RuntimeRole = "agent" | "user" | "tool" | "system";

export interface RuntimeTranscriptItem {
  id: string;
  role: RuntimeRole;
  text: string;
  time: string;
  tool_name?: string | null;
  tool_status?: string | null;
  latency_ms?: number | null;
}

export interface RuntimeWorkflowTransition {
  turn: number;
  from: string;
  to: string;
  reason: string;
  automatic: boolean;
  tool_call_id: number | null;
  condition: unknown;
}

export interface RuntimeWorkflowState {
  schema_version?: number;
  node_id?: string;
  visited?: string[];
  ended?: boolean;
  turn?: number;
  transition_count?: number;
  turn_automatic_count?: number;
  transitions?: RuntimeWorkflowTransition[];
  waiting_reason?: string;
  limit_reached?: string;
  limit_detail?: string;
  last_transition?: RuntimeWorkflowTransition;
  last_waiting?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface RuntimeSession {
  id: string;
  release_id: string | null;
  agent_id: string;
  agent_name: string;
  conversation_id: string;
  channel: string;
  status: RuntimeSessionStatus;
  preview: boolean;
  user_name: string;
  user_email: string;
  turn_count: number;
  created_at: string;
  updated_at: string;
  ended_at: string | null;
  transcript: RuntimeTranscriptItem[];
  workflow_state: RuntimeWorkflowState;
}

export interface RuntimeCitation {
  chunk_id: number;
  document_id: string;
  document_name: string;
  ordinal: number;
  text: string;
  score: number;
}

export interface RuntimeToolCall {
  call_id: number;
  tool_id: string;
  name: string;
  status: "success" | "error";
  latency_ms: number;
  result?: unknown;
  error: string;
}

export interface RuntimeGuardrailEvent {
  guardrail_id: string;
  name: string;
  kind: string;
  action: string;
  direction: "input" | "output";
  detail: string;
}

export interface RuntimeReply {
  session_id: string;
  message: RuntimeTranscriptItem;
  citations: RuntimeCitation[];
  tool_calls: RuntimeToolCall[];
  guardrails: RuntimeGuardrailEvent[];
  provider: RuntimeProvider;
  provider_error: string | null;
  preview_requested_model?: string | null;
  took_ms: number;
  session_status: RuntimeSessionStatus;
  workflow_state: RuntimeWorkflowState;
  turn_id?: string;
}

export type RuntimeEvent =
  | { type: "session.ready"; protocol: string; session: RuntimeSession }
  | {
      type: "audio.ready";
      protocol: string;
      session: RuntimeSession;
      format: "pcm16";
      sample_rate: number;
      channels: number;
      stt_provider: string;
      tts_provider: string;
      worker_id?: string;
      worker_pid?: number;
      /** Present and true when the server accepts `playback.progress`. */
      playback_feedback?: boolean;
      /** Present and true when the server accepts `playback.summary`. */
      playback_summary?: boolean;
    }
  | { type: "transcript.user"; text: string; final: boolean; turn_id?: string }
  | { type: "assistant.started"; turn_id?: string }
  | { type: "assistant.delta"; text: string; turn_id?: string }
  | ({ type: "assistant.completed" } & RuntimeReply)
  | {
      type: "audio.started";
      sample_rate?: number;
      generation?: number;
      playback_id?: string;
      turn_id?: string;
    }
  | { type: "audio.completed"; generation?: number; playback_id?: string; turn_id?: string }
  | {
      type: "audio.interrupted";
      generation?: number;
      request_id?: string;
      playback_id?: string;
      turn_id?: string;
    }
  | {
      type: "session.ended";
      session: RuntimeSession | { id: string; status: RuntimeSessionStatus };
    }
  | { type: "pong" }
  | { type: "error"; detail: string; code?: string };

const API_BASE = "/api/v1";

const REQUEST_TIMEOUT_MS = 4000;

export function runtimeSocketUrl(sessionId: string): string {
  return `${window.location.origin.replace(/^http/, "ws")}${API_BASE}/runtime/sessions/${encodeURIComponent(sessionId)}/stream`;
}

export function runtimeAudioSocketUrl(sessionId: string): string {
  return `${window.location.origin.replace(/^http/, "ws")}${API_BASE}/runtime/sessions/${encodeURIComponent(sessionId)}/audio?output_rate=48000`;
}

export function createConnectionTicket(sessionId: string, voice: boolean) {
  return runtimeRequest<{ ticket: string; protocol: string; expires_in: number }>(
    `/runtime/sessions/${encodeURIComponent(sessionId)}/connection-ticket?transport=${voice ? "audio" : "stream"}`,
    { method: "POST" }
  );
}

async function runtimeRequest<T>(path: string, init: RequestInit): Promise<T> {
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const response = await fetch(`${API_BASE}${path}`, {
      ...init,
      credentials: "include",
      signal: controller.signal,
      headers: {
        "Content-Type": "application/json",
        ...init.headers,
      },
    });
    if (!response.ok) {
      let detail = `Runtime request failed (${response.status})`;
      try {
        const body = (await response.json()) as { detail?: string };
        if (body.detail) detail = body.detail;
      } catch {
        // Keep the status-based message when the body is not JSON.
      }
      throw new Error(detail);
    }
    return (await response.json()) as T;
  } finally {
    window.clearTimeout(timeout);
  }
}

export interface VoiceReadiness {
  ready: boolean;
  code: string | null;
  detail: string | null;
  llm_connection_id: string | null;
  speech_connection_id: string | null;
  local_fallback: boolean;
  llm_model: string | null;
}

export function getVoiceReadiness(agentId: string): Promise<VoiceReadiness> {
  return runtimeRequest<VoiceReadiness>(
    `/runtime/voice-readiness?agent_id=${encodeURIComponent(agentId)}`,
    { method: "GET", cache: "no-store" }
  );
}

export function createRuntimeSession(input: {
  agentId: string;
  userName?: string;
  userEmail?: string;
}): Promise<RuntimeSession> {
  return runtimeRequest<RuntimeSession>("/runtime/sessions", {
    method: "POST",
    body: JSON.stringify({
      agent_id: input.agentId,
      channel: "Web",
      preview: true,
      user_name: input.userName ?? "Preview caller",
      user_email: input.userEmail ?? "preview@oneone.local",
    }),
  });
}

export function sendRuntimeMessage(sessionId: string, text: string): Promise<RuntimeReply> {
  return runtimeRequest<RuntimeReply>(`/runtime/sessions/${sessionId}/messages`, {
    method: "POST",
    body: JSON.stringify({ text }),
  });
}

export function endRuntimeSession(
  sessionId: string,
  outcome = "Preview ended"
): Promise<RuntimeSession> {
  return runtimeRequest<RuntimeSession>(`/runtime/sessions/${sessionId}/end`, {
    method: "POST",
    body: JSON.stringify({ outcome }),
  });
}
