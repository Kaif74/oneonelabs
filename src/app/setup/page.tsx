import { redirect } from "next/navigation";

import { SetupView } from "@/components/setup/setup-view";
import { requireServerAuthSession } from "@/lib/oneone-api-server";

export const dynamic = "force-dynamic";

export default async function SetupPage() {
  const session = await requireServerAuthSession("/setup");
  if (session.authMode !== "session") redirect("/");

  return (
    <SetupView
      user={{
        id: session.user.id,
        email: session.user.email,
        name: session.user.name,
      }}
      workspaces={session.workspaces.map((workspace) => ({
        id: workspace.id,
        name: workspace.name,
        slug: workspace.slug,
        role: workspace.role,
      }))}
      currentWorkspaceId={session.workspace.id}
    />
  );
}
