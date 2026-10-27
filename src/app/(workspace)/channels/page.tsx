import { ChannelsView } from "@/components/channels/channels-view";
import { getChannelStats, listAgents, listChannels } from "@/lib/oneone-api";

export default async function ChannelsPage() {
  const [channels, stats, agents] = await Promise.all([
    listChannels(),
    getChannelStats(),
    listAgents(),
  ]);
  return <ChannelsView items={channels} stats={stats} agentItems={agents} />;
}
