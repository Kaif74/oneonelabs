export interface AuthUser {
  id: string;
  email: string;
  name: string;
  avatarColor: string;
}

export interface AuthWorkspace {
  id: string;
  name: string;
  slug: string;
  plan: string;
  role: string;
}

export type AuthMode = "session" | "api_key";

export interface AuthSession {
  user: AuthUser;
  workspace: AuthWorkspace;
  role: string;
  workspaces: AuthWorkspace[];
  authMode: AuthMode;
  token?: string | null;
}

export function canManageWorkspaceCredentials(session?: Pick<AuthSession, "authMode" | "role"> | null): boolean {
  return session?.authMode === "session" && (session.role === "owner" || session.role === "admin");
}

// Content editing is available to interactive workspace editors (member), admins, and owners.
export function canEditWorkspaceContent(session?: Pick<AuthSession, "authMode" | "role"> | null): boolean {
  return session?.authMode === "session" && ["owner", "admin", "member"].includes(session.role);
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

export function userInitials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

export function workspaceInitial(name: string): string {
  return name.trim().charAt(0).toUpperCase() || "W";
}

export function roleLabel(role: string): string {
  return role.charAt(0).toUpperCase() + role.slice(1);
}

export function planLabel(plan: string): string {
  return `${plan.charAt(0).toUpperCase()}${plan.slice(1)} plan`;
}
