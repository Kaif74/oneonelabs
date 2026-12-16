import { useCallback, useSyncExternalStore } from "react";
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
const publishStateEvents = new EventTarget();
const publishingAgents = new Set<string>();

function agentPath(agentId: string) {
  return `/agents/${encodeURIComponent(agentId)}`;
}

export function listAgentReleases(agentId: string) {
  return request<PublishedRelease[]>(`${agentPath(agentId)}/releases`);
}

export function publishAgentRelease(agentId: string): Promise<PublishedRelease> | null {
  // Claim the agent before sending the request; pending UI state alone cannot
  // prevent two controls from being activated during the same render.
  if (publishingAgents.has(agentId)) return null;
  publishingAgents.add(agentId);
  publishStateEvents.dispatchEvent(new Event(agentId));
  return (async () => {
    try {
      const release = await request<PublishedRelease>(`${agentPath(agentId)}/publish`, {
        method: "POST",
        body: {},
      });
      publicationEvents.dispatchEvent(new Event(agentId));
      return release;
    } finally {
      publishingAgents.delete(agentId);
      publishStateEvents.dispatchEvent(new Event(agentId));
    }
  })();
}

export function useAgentPublishing(agentId: string) {
  const subscribe = useCallback((listener: () => void) => {
    publishStateEvents.addEventListener(agentId, listener);
    return () => publishStateEvents.removeEventListener(agentId, listener);
  }, [agentId]);

  return useSyncExternalStore(subscribe, () => publishingAgents.has(agentId), () => false);
}

export function onAgentReleasePublished(agentId: string, listener: () => void) {
  publicationEvents.addEventListener(agentId, listener);
  return () => publicationEvents.removeEventListener(agentId, listener);
}
