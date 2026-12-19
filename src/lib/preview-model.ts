import type { VoiceReadiness } from "@/lib/runtime-client";

export type PreviewModelSetup =
  | { kind: "unchecked" | "checking" | "failed" }
  | { kind: "checked"; model: string | null; modelUnavailable: boolean; voiceReady: boolean };

const modelBlocked = new Set(["llm_missing", "llm_unavailable", "llm_unconfigured"]);

export function safePreviewModel(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const label = value.trim();
  if (!/^[A-Za-z0-9][A-Za-z0-9._+@:/ -]{0,99}$/.test(label) || label.includes("://") ||
      /^(?:(?:sk-|gsk_|gh[pousr]_|eyJ)\S{12,}|bearer )/i.test(label)) return null;
  return label;
}

export function previewModelSetup(
  readiness: Pick<VoiceReadiness, "ready" | "code" | "llm_model">,
): PreviewModelSetup {
  const modelUnavailable = readiness.code !== null && modelBlocked.has(readiness.code);
  return {
    kind: "checked",
    model: modelUnavailable ? null : safePreviewModel(readiness.llm_model),
    modelUnavailable,
    voiceReady: readiness.ready === true,
  };
}

export function previewModelText(setup: PreviewModelSetup, requested: string | null): string {
  if (requested) return `Requested for last reply: ${requested}`;
  if (setup.kind === "checking") return "Checking preview model…";
  if (setup.kind === "checked") {
    if (setup.modelUnavailable) return "Text model unavailable";
    if (setup.model) return `Configured text model: ${setup.model}`;
  }
  return "Preview model not confirmed";
}
