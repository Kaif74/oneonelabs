import { OutboundView } from "@/components/outbound/outbound-view";
import { canEditWorkspaceContent } from "@/lib/auth-types";
import { getCampaignStats, listAgents, listCampaigns } from "@/lib/oneone-api";
import { requireServerAuthSession } from "@/lib/oneone-api-server";

export default async function OutboundPage() {
  const [campaigns, stats, agents, session] = await Promise.all([
    listCampaigns(),
    getCampaignStats(),
    listAgents(),
    requireServerAuthSession("/outbound"),
  ]);
  const canEdit = canEditWorkspaceContent(session);
  return (
    <OutboundView
      key={JSON.stringify([session.user.id, session.workspace.id, canEdit])}
      items={campaigns}
      stats={stats}
      agentItems={agents}
      canEdit={canEdit}
    />
  );
}
