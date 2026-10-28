import { OutboundView } from "@/components/outbound/outbound-view";
import { getCampaignStats, listAgents, listCampaigns } from "@/lib/oneone-api";

export default async function OutboundPage() {
  const [campaigns, stats, agents] = await Promise.all([
    listCampaigns(),
    getCampaignStats(),
    listAgents(),
  ]);
  return <OutboundView items={campaigns} stats={stats} agentItems={agents} />;
}
