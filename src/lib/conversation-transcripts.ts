import type { ConversationPage } from "./oneone-api";

export type ConversationInspectionPage = ConversationPage & {
  deferredTranscriptIds?: readonly string[];
};

// Keep the first selected conversation ready on arrival. Empty transcripts
// are already known to be empty; only strip transcript text not yet shown.
export function deferOffscreenConversationTranscripts(page: ConversationPage): ConversationInspectionPage {
  const deferredTranscriptIds: string[] = [];
  const items = page.items.map((item, index) => {
    if (index === 0 || item.transcript.length === 0) return item;
    deferredTranscriptIds.push(item.id);
    return { ...item, transcript: [] };
  });
  return deferredTranscriptIds.length ? { ...page, items, deferredTranscriptIds } : page;
}
