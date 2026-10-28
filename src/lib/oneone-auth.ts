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
  last_used_at: string | null;
  revoked_at: string | null;
  created_at: string;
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
  lastUsedAt: string | null;
  revokedAt: string | null;
  createdAt: string;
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
    lastUsedAt: key.last_used_at,
    revokedAt: key.revoked_at,
    createdAt: key.created_at,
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

export async function inviteMember(input: {
  email: string;
  name?: string;
  role: string;
}): Promise<AuthMember> {
  return mapMember(
    await authRequest<ApiMember>("/auth/members", {
      method: "POST",
      body: {
        email: input.email,
        name: input.name ?? "",
        role: input.role,
      },
    })
  );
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

export async function createApiKey(input: {
  name: string;
  role: string;
}): Promise<AuthApiKey & { secret: string }> {
  const key = await authRequest<ApiKey & { secret: string }>("/auth/api-keys", {
    method: "POST",
    body: { name: input.name, role: input.role },
  });
  return { ...mapApiKey(key), secret: key.secret };
}

export async function revokeApiKey(keyId: string): Promise<void> {
  await authRequest<Record<string, never>>(
    `/auth/api-keys/${encodeURIComponent(keyId)}`,
    { method: "DELETE" }
  );
}
