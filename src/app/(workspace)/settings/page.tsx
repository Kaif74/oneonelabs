import { SettingsView } from "@/components/settings/settings-view";
import { getServerAuthSession } from "@/lib/oneone-api-server";

export default async function SettingsPage({
  searchParams,
}: {
  searchParams: Promise<{ section?: string | string[] }>;
}) {
  const [{ section }, { session }] = await Promise.all([searchParams, getServerAuthSession()]);
  const initialSection = typeof section === "string" ? section : undefined;
  const settingsKey = JSON.stringify([session?.user.id, session?.workspace.id, initialSection]);
  return <SettingsView key={settingsKey} initialSection={initialSection} />;
}
