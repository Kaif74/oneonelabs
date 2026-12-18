import { cookies, headers } from "next/headers";
import { redirect } from "next/navigation";
import { cache } from "react";

import {
  authContinuation,
  PROTECTED_TARGET_HEADER,
  protectedReturnTo,
  SESSION_UNAVAILABLE_PATH,
} from "./auth-navigation";
import type { AuthSession } from "./auth-types";
import { API_BASE, getAgentFromApi, listAgentDirectory, setApiContextProvider } from "./oneone-api";
import { mapSession } from "./oneone-auth";

const SESSION_COOKIE = "oneone_session";
const SESSION_TIMEOUT_MS = 1500;

const getProtectedTarget = cache(async () =>
  protectedReturnTo((await headers()).get(PROTECTED_TARGET_HEADER)),
);
const getSessionToken = cache(async () => (await cookies()).get(SESSION_COOKIE)?.value);

// Page data requests may start in parallel with their layout. Check the same
// cached session before those requests too, rather than letting a backend 401
// throw while the layout is still deciding where to send a signed-out user.
setApiContextProvider(async () => {
  if (await getProtectedTarget()) await requireServerAuthSession();
  const token = await getSessionToken();
  const cookieHeaders: Record<string, string> = token
    ? { cookie: `${SESSION_COOKIE}=${encodeURIComponent(token)}` }
    : {};
  return { baseUrl: API_BASE, headers: cookieHeaders };
});

export type ServerAuthResult =
  | { status: "authenticated"; session: AuthSession }
  | { status: "unauthorized" | "unavailable"; session: null };

export const getServerAuthSession = cache(async (): Promise<ServerAuthResult> => {
  const token = await getSessionToken();
  if (!token) return { status: "unauthorized", session: null };
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), SESSION_TIMEOUT_MS);
  try {
    const response = await fetch(`${API_BASE}/auth/me`, {
      cache: "no-store",
      headers: { cookie: `${SESSION_COOKIE}=${encodeURIComponent(token)}` },
      signal: controller.signal,
    });
    if (response.status === 401) return { status: "unauthorized", session: null };
    if (!response.ok) return { status: "unavailable", session: null };
    const payload = (await response.json()) as Parameters<typeof mapSession>[0];
    return { status: "authenticated", session: mapSession(payload) };
  } catch {
    return { status: "unavailable", session: null };
  } finally {
    clearTimeout(timeout);
  }
});

export async function requireServerAuthSession(fallback = "/"): Promise<AuthSession> {
  const auth = await getServerAuthSession();
  if (auth.session) return auth.session;
  const target = (await getProtectedTarget()) ?? fallback;
  redirect(authContinuation(
    auth.status === "unauthorized" ? "/login" : SESSION_UNAVAILABLE_PATH,
    target,
  ));
}

export const getServerAgent = cache(async (agentId: string) => {
  await requireServerAuthSession(`/agents/${agentId}`);
  return getAgentFromApi(agentId);
});

export async function getNavigationDirectory(limit: number) {
  try {
    return await listAgentDirectory(limit);
  } catch (error) {
    console.error("Could not load the agent navigation directory", error);
    return [];
  }
}
