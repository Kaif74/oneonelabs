import { API_BASE, ApiError } from "./oneone-api";
import type {
  DataPurgeResult,
  DataPurgeScope,
  DataRetention,
} from "./types";

const REQUEST_TIMEOUT_MS = 30_000;

interface ApiRetention {
  workspace_id: string;
  workspace_name: string;
  purge_confirmation_phrase?: string;
  retention_days: number;
  recording_enabled: boolean;
  recording_consent_mode: string;
  recording_retention_days: number;
  recording_disclosure_text: string;
  storage: string;
  updated_at: string;
}

interface ApiPurgeResult {
  scope: string;
  deleted: Record<string, number>;
  unlinked: Record<string, number>;
  deleted_total: number;
  purged_at: string;
}

export interface DataRetentionWithPurgeConfirmation extends DataRetention {
  purgeConfirmationPhrase: string | null;
}

function mapRetention(retention: ApiRetention): DataRetentionWithPurgeConfirmation {
  return {
    workspaceId: retention.workspace_id,
    workspaceName: retention.workspace_name,
    purgeConfirmationPhrase: retention.purge_confirmation_phrase || null,
    retentionDays: retention.retention_days,
    recordingEnabled: retention.recording_enabled,
    recordingConsentMode: retention.recording_consent_mode,
    recordingRetentionDays: retention.recording_retention_days,
    recordingDisclosureText: retention.recording_disclosure_text,
    storage: retention.storage,
    updatedAt: retention.updated_at,
  };
}

function mapPurgeResult(result: ApiPurgeResult): DataPurgeResult {
  return {
    scope: result.scope as DataPurgeScope,
    deleted: result.deleted,
    unlinked: result.unlinked,
    deletedTotal: result.deleted_total,
    purgedAt: result.purged_at,
  };
}

async function errorFromResponse(response: Response): Promise<ApiError> {
  let detail = `Request failed (${response.status})`;
  try {
    const payload = (await response.json()) as { detail?: string };
    if (payload.detail) detail = payload.detail;
  } catch {
    // Keep the status-based message when the body is not JSON.
  }
  return new ApiError(detail, response.status);
}

async function dataRequest<T>(
  path: string,
  options: { method?: "GET" | "PATCH" | "POST"; body?: unknown } = {}
): Promise<T> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const response = await fetch(`${API_BASE}${path}`, {
      method: options.method ?? "GET",
      cache: "no-store",
      credentials: "include",
      headers: options.body ? { "Content-Type": "application/json" } : undefined,
      body: options.body ? JSON.stringify(options.body) : undefined,
      signal: controller.signal,
    });
    if (!response.ok) throw await errorFromResponse(response);
    return (await response.json()) as T;
  } finally {
    clearTimeout(timeout);
  }
}

export async function getDataRetention(): Promise<DataRetentionWithPurgeConfirmation> {
  return mapRetention(await dataRequest<ApiRetention>("/data/retention"));
}

export interface RetentionPatch {
  retentionDays?: number;
  recordingEnabled?: boolean;
  recordingConsentMode?: string;
  recordingRetentionDays?: number;
  recordingDisclosureText?: string;
}

export async function updateDataRetention(
  patch: RetentionPatch | number
): Promise<DataRetentionWithPurgeConfirmation> {
  const body: Record<string, unknown> = {};
  const normalized = typeof patch === "number" ? { retentionDays: patch } : patch;
  if (normalized.retentionDays !== undefined) {
    body.retention_days = normalized.retentionDays;
  }
  if (normalized.recordingEnabled !== undefined) {
    body.recording_enabled = normalized.recordingEnabled;
  }
  if (normalized.recordingConsentMode !== undefined) {
    body.recording_consent_mode = normalized.recordingConsentMode;
  }
  if (normalized.recordingRetentionDays !== undefined) {
    body.recording_retention_days = normalized.recordingRetentionDays;
  }
  if (normalized.recordingDisclosureText !== undefined) {
    body.recording_disclosure_text = normalized.recordingDisclosureText;
  }
  return mapRetention(
    await dataRequest<ApiRetention>("/data/retention", {
      method: "PATCH",
      body,
    })
  );
}

export async function purgeWorkspaceData(input: {
  workspaceId: string;
  confirmation: string;
  scope: DataPurgeScope;
}): Promise<DataPurgeResult> {
  return mapPurgeResult(
    await dataRequest<ApiPurgeResult>("/data/purge", {
      method: "POST",
      body: {
        workspace_id: input.workspaceId,
        confirmation: input.confirmation,
        scope: input.scope,
      },
    })
  );
}

export async function exportWorkspaceData(): Promise<{
  blob: Blob;
  filename: string;
}> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const response = await fetch(`${API_BASE}/data/export`, {
      cache: "no-store",
      credentials: "include",
      signal: controller.signal,
    });
    if (!response.ok) throw await errorFromResponse(response);
    const disposition = response.headers.get("content-disposition") ?? "";
    const match = /filename="?([^";]+)"?/i.exec(disposition);
    return {
      blob: await response.blob(),
      filename: match?.[1] ?? "workspace-data-export.json",
    };
  } finally {
    clearTimeout(timeout);
  }
}
