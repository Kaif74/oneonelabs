import { request } from "./oneone-api";

export interface PublishedRelease {
  id: string;
  agent_id: string;
  label: string;
  digest: string;
  created_at: string;
}

// A local update signal for release history mounted in the same app. The
// history panel still reads the canonical list rather than assuming order.
const publicationEvents = new EventTarget();

function agentPath(agentId: string) {
  return `/agents/${encodeURIComponent(agentId)}`;
}

export function listAgentReleases(agentId: string) {
  return request<PublishedRelease[]>(`${agentPath(agentId)}/releases`);
}

export async function publishAgentRelease(agentId: string) {
  const release = await request<PublishedRelease>(`${agentPath(agentId)}/publish`, {
    method: "POST",
    body: {},
  });
  publicationEvents.dispatchEvent(new Event(agentId));
  return release;
}

export function onAgentReleasePublished(agentId: string, listener: () => void) {
  publicationEvents.addEventListener(agentId, listener);
  return () => publicationEvents.removeEventListener(agentId, listener);
}
