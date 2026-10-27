import { ToolsView } from "@/components/tools/tools-view";
import { listTools } from "@/lib/oneone-api";

export default async function ToolsPage() {
  const tools = await listTools();
  return <ToolsView items={tools} />;
}
