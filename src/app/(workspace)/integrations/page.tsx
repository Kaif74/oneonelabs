import { IntegrationsView } from "@/components/integrations/integrations-view";
import { getServerAuthSession } from "@/lib/oneone-api-server";

export default async function IntegrationsPage() {
  const { session } = await getServerAuthSession();
  const canManage = session !== null && ["member", "admin", "owner"].includes(session.role);
  return <IntegrationsView canManage={canManage} />;
}
