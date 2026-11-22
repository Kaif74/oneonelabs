import { SettingsView } from "@/components/settings/settings-view";

export default async function SettingsPage({
  searchParams,
}: {
  searchParams: Promise<{ section?: string | string[] }>;
}) {
  const { section } = await searchParams;
  const initialSection = typeof section === "string" ? section : undefined;
  return <SettingsView key={initialSection ?? ""} initialSection={initialSection} />;
}
