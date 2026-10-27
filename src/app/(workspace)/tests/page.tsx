import { TestsView } from "@/components/tests/tests-view";
import { getTestStats, listAgents, listTests } from "@/lib/oneone-api";

export default async function TestsPage() {
  const [tests, stats, agents] = await Promise.all([
    listTests(),
    getTestStats(),
    listAgents(),
  ]);
  return <TestsView items={tests} stats={stats} agentItems={agents} />;
}
