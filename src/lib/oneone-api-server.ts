import { cookies } from "next/headers";
import { cache } from "react";

import type { AuthSession } from "./auth-types";
import { API_BASE, getAgentFromApi, listAgentDirectory, setApiContextProvider } from "./oneone-api";
import { mapSession } from "./oneone-auth";

const SESSION_COOKIE = "oneone_session";
const SESSION_TIMEOUT_MS = 1500;

// Server components call the same API helpers as the browser, but the
// incoming session cookie is not forwarded automatically by fetch.
setApiContextProvider(async () => {
  const store = await cookies();
  const token = store.get(SESSION_COOKIE)?.value;
  const headers: Record<string, string> = token
    ? { cookie: `${SESSION_COOKIE}=${encodeURIComponent(token)}` }
    : {};
  return { baseUrl: API_BASE, headers };
});

export interface ServerAuthResult {
  session: AuthSession | null;
  unauthorized: boolean;
}

export const getServerAgent = cache(getAgentFromApi);

export async function getNavigationDirectory(limit: number) {
  try {
    return await listAgentDirectory(limit);
  } catch (error) {
    console.error("Could not load the agent navigation directory", error);
    return [];
  }
}

export const getServerAuthSession = cache(async (): Promise<ServerAuthResult> => {
  const store = await cookies();
  const token = store.get(SESSION_COOKIE)?.value;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), SESSION_TIMEOUT_MS);
  try {
    const response = await fetch(`${API_BASE}/auth/me`, {
      cache: "no-store",
      headers: token
        ? { cookie: `${SESSION_COOKIE}=${encodeURIComponent(token)}` }
        : undefined,
      signal: controller.signal,
    });
    if (response.status === 401) {
      return { session: null, unauthorized: true };
    }
    if (!response.ok) {
      return { session: null, unauthorized: false };
    }
    const payload = (await response.json()) as Parameters<typeof mapSession>[0];
    return { session: mapSession(payload), unauthorized: false };
  } catch {
    return { session: null, unauthorized: false };
  } finally {
    clearTimeout(timeout);
  }
});
