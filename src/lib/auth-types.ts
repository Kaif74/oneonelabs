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

export type AuthMode = "session" | "api_key" | "demo";

export interface AuthSession {
  user: AuthUser;
  workspace: AuthWorkspace;
  role: string;
  workspaces: AuthWorkspace[];
  authMode: AuthMode;
  token?: string | null;
}

export const fallbackAuthSession: AuthSession = {
  user: {
    id: "usr_inni",
    email: "inni@oneonelabs.dev",
    name: "Inni",
    avatarColor: "blue",
  },
  workspace: {
    id: "ws_demo",
    name: "Inni's workspace",
    slug: "inni",
    plan: "builder",
    role: "owner",
  },
  role: "owner",
  workspaces: [
    {
      id: "ws_demo",
      name: "Inni's workspace",
      slug: "inni",
      plan: "builder",
      role: "owner",
    },
  ],
  authMode: "demo",
};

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
