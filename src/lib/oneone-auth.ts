import { API_BASE } from "./oneone-api";
import type {
  AuthSession,
  AuthUser,
  AuthWorkspace,
} from "./auth-types";

const REQUEST_TIMEOUT_MS = 5000;

interface ApiUser {
  id: string;
  email: string;
  name: string;
  avatar_color: string;
}

interface ApiWorkspace {
  id: string;
  name: string;
  slug: string;
  plan: string;
  role: string;
}

interface ApiSession {
  user: ApiUser;
  workspace: ApiWorkspace;
  role: string;
  workspaces: ApiWorkspace[];
  auth_mode: AuthSession["authMode"];
  token?: string | null;
}

interface ApiMember {
  id: string;
  user_id: string;
  name: string;
  email: string;
  role: string;
  avatar_color: string;
  created_at: string;
}

interface ApiKey {
  id: string;
  name: string;
  prefix: string;
  role: string;
  key_type?: "role" | "scoped";
  scopes?: string[];
  expires_at?: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
  created_at: string;
}

interface ApiKeyScope {
  name: string;
  description: string;
  group: string;
  in_preset: boolean;
}

interface ApiKeyPreset {
  id: string;
  name: string;
  description: string;
  scopes: string[];
  ttl_days: number | null;
}

interface ApiKeyCatalogResponse {
  presets: ApiKeyPreset[];
  scopes: ApiKeyScope[];
  default_preset: string;
}

export interface AuthMember {
  id: string;
  userId: string;
  name: string;
  email: string;
  role: string;
  avatarColor: string;
  createdAt: string;
}

export interface AuthApiKey {
  id: string;
  name: string;
  prefix: string;
  role: string;
  keyType: "role" | "scoped";
  scopes: string[];
  expiresAt: string | null;
  lastUsedAt: string | null;
  revokedAt: string | null;
  createdAt: string;
}

export interface AuthApiKeyScope {
  name: string;
  description: string;
  group: string;
  inPreset: boolean;
}

export interface AuthApiKeyPreset {
  id: string;
  name: string;
  description: string;
  scopes: string[];
  ttlDays: number | null;
}

export interface AuthApiKeyCatalog {
  presets: AuthApiKeyPreset[];
  scopes: AuthApiKeyScope[];
  defaultPreset: string;
}

export class AuthApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "AuthApiError";
    this.status = status;
  }
}

function mapWorkspace(workspace: ApiWorkspace): AuthWorkspace {
  return {
    id: workspace.id,
    name: workspace.name,
    slug: workspace.slug,
    plan: workspace.plan,
    role: workspace.role,
  };
}

function mapUser(user: ApiUser): AuthUser {
  return {
    id: user.id,
    email: user.email,
    name: user.name,
    avatarColor: user.avatar_color,
  };
}

export function mapSession(session: ApiSession): AuthSession {
  return {
    user: mapUser(session.user),
    workspace: mapWorkspace(session.workspace),
    role: session.role,
    workspaces: session.workspaces.map(mapWorkspace),
    authMode: session.auth_mode,
    token: session.token ?? null,
  };
}

function mapMember(member: ApiMember): AuthMember {
  return {
    id: member.id,
    userId: member.user_id,
    name: member.name,
    email: member.email,
    role: member.role,
    avatarColor: member.avatar_color,
    createdAt: member.created_at,
  };
}

function mapApiKey(key: ApiKey): AuthApiKey {
  return {
    id: key.id,
    name: key.name,
    prefix: key.prefix,
    role: key.role,
    keyType: key.key_type === "scoped" ? "scoped" : "role",
    scopes: key.scopes ?? [],
    expiresAt: key.expires_at ?? null,
    lastUsedAt: key.last_used_at,
    revokedAt: key.revoked_at,
    createdAt: key.created_at,
  };
}

function mapApiKeyCatalog(catalog: ApiKeyCatalogResponse): AuthApiKeyCatalog {
  return {
    defaultPreset: catalog.default_preset,
    presets: catalog.presets.map((preset) => ({
      id: preset.id,
      name: preset.name,
      description: preset.description,
      scopes: preset.scopes,
      ttlDays: preset.ttl_days,
    })),
    scopes: catalog.scopes.map((scope) => ({
      name: scope.name,
      description: scope.description,
      group: scope.group,
      inPreset: scope.in_preset,
    })),
  };
}

async function authRequest<T>(
  path: string,
  options: {
    method?: "GET" | "POST" | "PATCH" | "DELETE";
    body?: unknown;
    timeoutMs?: number;
  } = {}
): Promise<T> {
  const controller = new AbortController();
  const timeout = setTimeout(
    () => controller.abort(),
    options.timeoutMs ?? REQUEST_TIMEOUT_MS
  );
  try {
    const response = await fetch(`${API_BASE}${path}`, {
      method: options.method ?? "GET",
      cache: "no-store",
      credentials: "include",
      headers: options.body ? { "Content-Type": "application/json" } : undefined,
      body: options.body ? JSON.stringify(options.body) : undefined,
      signal: controller.signal,
    });
    if (!response.ok) {
      let detail = `Request failed (${response.status})`;
      try {
        const payload = (await response.json()) as { detail?: string };
        if (payload.detail) detail = payload.detail;
      } catch {
        // Keep the status-based message when the body is not JSON.
      }
      throw new AuthApiError(detail, response.status);
    }
    if (response.status === 204) return {} as T;
    return (await response.json()) as T;
  } finally {
    clearTimeout(timeout);
  }
}

export async function getAuthSession(): Promise<AuthSession | null> {
  try {
    return mapSession(await authRequest<ApiSession>("/auth/me"));
  } catch {
    return null;
  }
}

export async function login(email: string, password: string): Promise<AuthSession> {
  return mapSession(
    await authRequest<ApiSession>("/auth/login", {
      method: "POST",
      body: { email, password },
    })
  );
}

export async function register(input: {
  email: string;
  password: string;
  name: string;
  workspaceName: string;
}): Promise<AuthSession> {
  return mapSession(
    await authRequest<ApiSession>("/auth/register", {
      method: "POST",
      body: {
        email: input.email,
        password: input.password,
        name: input.name,
        workspace_name: input.workspaceName,
      },
    })
  );
}

export async function requestPasswordReset(email: string): Promise<void> {
  await authRequest<{ ok: boolean }>("/auth/password/forgot", {
    method: "POST",
    body: { email },
  });
}

export async function resetPassword(token: string, newPassword: string): Promise<void> {
  await authRequest<{ ok: boolean }>("/auth/password/reset", {
    method: "POST",
    body: { token, new_password: newPassword },
  });
}

export async function logout(): Promise<void> {
  try {
    await authRequest<{ ok: boolean }>("/auth/logout", { method: "POST" });
  } catch {
    // The cookie is cleared locally even if the backend is unreachable.
  }
}

export async function switchWorkspace(workspaceId: string): Promise<AuthSession> {
  return mapSession(
    await authRequest<ApiSession>("/auth/workspace", {
      method: "POST",
      body: { workspace_id: workspaceId },
    })
  );
}

export async function createWorkspace(name: string): Promise<AuthWorkspace> {
  return mapWorkspace(
    await authRequest<ApiWorkspace>("/auth/workspaces", {
      method: "POST",
      body: { name },
    })
  );
}

export async function listMembers(): Promise<AuthMember[]> {
  const members = await authRequest<ApiMember[]>("/auth/members");
  return members.map(mapMember);
}

export interface MemberInviteResult {
  member: AuthMember | null;
  invitation: { id: string; email: string; role: string; expiresAt: string; createdAt: string } | null;
  inviteUrl: string | null;
}

export async function acceptInvite(input: { token: string; name: string; password: string }): Promise<AuthSession> {
  return mapSession(
    await authRequest<ApiSession>("/auth/accept-invite", {
      method: "POST",
      body: { token: input.token, name: input.name, password: input.password },
    })
  );
}

export async function inviteMember(input: {
  email: string;
  name?: string;
  role: string;
}): Promise<MemberInviteResult> {
  const data = await authRequest<{
    member: ApiMember | null;
    invitation: {
      id: string;
      email: string;
      role: string;
      expires_at: string;
      created_at: string;
    } | null;
    invite_url: string | null;
  }>("/auth/members", {
    method: "POST",
    body: {
      email: input.email,
      name: input.name ?? "",
      role: input.role,
    },
  });
  return {
    member: data.member ? mapMember(data.member) : null,
    invitation: data.invitation
      ? {
          id: data.invitation.id,
          email: data.invitation.email,
          role: data.invitation.role,
          expiresAt: data.invitation.expires_at,
          createdAt: data.invitation.created_at,
        }
      : null,
    inviteUrl: data.invite_url ?? null,
  };
}

export interface WorkspaceSettings {
  id: string;
  name: string;
  slug: string;
  plan: string;
  region: string;
  timezone: string;
  retentionDays: number;
  logoUrl: string;
  billingEmail: string;
}

interface ApiWorkspaceSettings {
  id: string;
  name: string;
  slug: string;
  plan: string;
  region: string;
  timezone: string;
  retention_days: number;
  logo_url: string;
  billing_email: string;
}

function mapWorkspaceSettings(settings: ApiWorkspaceSettings): WorkspaceSettings {
  return {
    id: settings.id,
    name: settings.name,
    slug: settings.slug,
    plan: settings.plan,
    region: settings.region,
    timezone: settings.timezone,
    retentionDays: settings.retention_days,
    logoUrl: settings.logo_url,
    billingEmail: settings.billing_email,
  };
}

export async function getWorkspaceSettings(): Promise<WorkspaceSettings> {
  return mapWorkspaceSettings(await authRequest<ApiWorkspaceSettings>("/auth/workspace"));
}

export async function updateWorkspaceSettings(patch: {
  name?: string;
  region?: string;
  timezone?: string;
  retentionDays?: number;
  logoUrl?: string;
  billingEmail?: string;
}): Promise<WorkspaceSettings> {
  const body: Record<string, unknown> = {};
  if (patch.name !== undefined) body.name = patch.name;
  if (patch.region !== undefined) body.region = patch.region;
  if (patch.timezone !== undefined) body.timezone = patch.timezone;
  if (patch.retentionDays !== undefined) body.retention_days = patch.retentionDays;
  if (patch.logoUrl !== undefined) body.logo_url = patch.logoUrl;
  if (patch.billingEmail !== undefined) body.billing_email = patch.billingEmail;
  return mapWorkspaceSettings(
    await authRequest<ApiWorkspaceSettings>("/auth/workspace", { method: "PATCH", body })
  );
}

export async function changePassword(currentPassword: string, newPassword: string): Promise<void> {
  await authRequest<{ ok: boolean }>("/auth/password", {
    method: "POST",
    body: { current_password: currentPassword, new_password: newPassword },
  });
}

export async function updateMemberRole(
  memberId: string,
  role: string
): Promise<AuthMember> {
  return mapMember(
    await authRequest<ApiMember>(`/auth/members/${encodeURIComponent(memberId)}`, {
      method: "PATCH",
      body: { role },
    })
  );
}

export async function removeMember(memberId: string): Promise<void> {
  await authRequest<Record<string, never>>(
    `/auth/members/${encodeURIComponent(memberId)}`,
    { method: "DELETE" }
  );
}

export async function listApiKeys(): Promise<AuthApiKey[]> {
  const keys = await authRequest<ApiKey[]>("/auth/api-keys");
  return keys.map(mapApiKey);
}

export async function getApiKeyCatalog(): Promise<AuthApiKeyCatalog> {
  return mapApiKeyCatalog(await authRequest<ApiKeyCatalogResponse>("/auth/api-keys/catalog"));
}

export async function createApiKey(input: {
  name: string;
  keyType?: "role" | "scoped";
  role?: string;
  preset?: string;
  scopes?: string[];
  expiresInDays?: number;
}): Promise<AuthApiKey & { secret: string }> {
  const body: Record<string, unknown> = { name: input.name };
  if (input.keyType) body.key_type = input.keyType;
  if (input.role) body.role = input.role;
  if (input.preset) body.preset = input.preset;
  if (input.scopes) body.scopes = input.scopes;
  if (input.expiresInDays) body.expires_in_days = input.expiresInDays;
  const key = await authRequest<ApiKey & { secret: string }>("/auth/api-keys", {
    method: "POST",
    body,
  });
  return { ...mapApiKey(key), secret: key.secret };
}

export async function rotateApiKey(keyId: string): Promise<AuthApiKey & { secret: string }> {
  const key = await authRequest<ApiKey & { secret: string }>(
    `/auth/api-keys/${encodeURIComponent(keyId)}/rotate`,
    { method: "POST" }
  );
  return { ...mapApiKey(key), secret: key.secret };
}

export async function revokeApiKey(keyId: string): Promise<void> {
  await authRequest<Record<string, never>>(
    `/auth/api-keys/${encodeURIComponent(keyId)}`,
    { method: "DELETE" }
  );
}
