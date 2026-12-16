import { OutboundView } from "@/components/outbound/outbound-view";
import { getCampaignStats, listAgents, listCampaigns } from "@/lib/oneone-api";
import { getServerAuthSession } from "@/lib/oneone-api-server";

export default async function OutboundPage() {
  const [campaigns, stats, agents, { session }] = await Promise.all([
    listCampaigns(),
    getCampaignStats(),
    listAgents(),
    getServerAuthSession(),
  ]);
  const canPreviewCsv =
    session?.authMode === "session" && ["owner", "admin", "member"].includes(session.role);
  return <OutboundView items={campaigns} stats={stats} agentItems={agents} canPreviewCsv={canPreviewCsv} />;
}
