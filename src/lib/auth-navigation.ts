const LOCAL_ORIGIN = "https://oneone.invalid";
const MAX_TARGET_LENGTH = 2048;
const WORKSPACE_PATHS = new Set([
  "/", "/architect", "/channels", "/conversations", "/developers", "/integrations",
  "/issues", "/knowledge-base", "/outbound", "/phone-numbers", "/settings", "/setup",
  "/tests", "/tools", "/users", "/voices", "/whatsapp",
]);

// Navigation context only. It never substitutes for the authenticated API session.
export const PROTECTED_TARGET_HEADER = "x-oneone-protected-target";
export const SESSION_UNAVAILABLE_PATH = "/session-unavailable";

export function protectedReturnTo(value: unknown): string | null {
  if (typeof value !== "string" || value.length > MAX_TARGET_LENGTH || !value.startsWith("/")) {
    return null;
  }
  // Accept only known application paths and the slug-based agent route group.
  // Check the raw path before URL parsing can normalize slashes or dot segments.
  const path = value.split(/[?#]/, 1)[0];
  const trimmed = path.replace(/\/$/, "") || "/";
  if (!WORKSPACE_PATHS.has(trimmed) && !/^\/agents(?:\/[a-z0-9-]+)*$/.test(trimmed)) {
    return null;
  }
  try {
    const url = new URL(value, LOCAL_ORIGIN);
    if (url.origin !== LOCAL_ORIGIN || url.pathname !== path || url.hash) return null;
    return url.pathname + url.search;
  } catch {
    return null;
  }
}

export function authContinuation(
  path: "/login" | typeof SESSION_UNAVAILABLE_PATH,
  target: unknown,
): string {
  const safe = protectedReturnTo(target);
  return safe && safe !== "/" ? `${path}?${new URLSearchParams({ returnTo: safe })}` : path;
}
