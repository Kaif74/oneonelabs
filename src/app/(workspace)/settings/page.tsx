import { SettingsView } from "@/components/settings/settings-view";
import { getServerAuthSession } from "@/lib/oneone-api-server";
import { canUseProviderSetup } from "@/lib/provider-client";

export default async function SettingsPage({
  searchParams,
}: {
  searchParams: Promise<{ section?: string | string[] }>;
}) {
  const [{ section }, { session }] = await Promise.all([searchParams, getServerAuthSession()]);
  const initialSection = typeof section === "string" ? section : undefined;
  const providerSetupAllowed = canUseProviderSetup(session);
  const settingsKey = JSON.stringify([session?.user.id, session?.workspace.id, initialSection, providerSetupAllowed]);
  return <SettingsView key={settingsKey} initialSection={initialSection} providerSetupAllowed={providerSetupAllowed} />;
}
