import { KnowledgeBaseView } from "@/components/knowledge/knowledge-base-view";
import { listKnowledgeDocuments } from "@/lib/oneone-api";

export default async function KnowledgeBasePage() {
  const documents = await listKnowledgeDocuments();
  return <KnowledgeBaseView items={documents} />;
}
