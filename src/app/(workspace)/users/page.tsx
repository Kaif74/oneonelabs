import { UsersView } from "@/components/users/users-view";
import { canEditWorkspaceContent } from "@/lib/auth-types";
import { requireServerAuthSession } from "@/lib/oneone-api-server";

export default async function UsersPage() {
  const session = await requireServerAuthSession("/users");
  const canEdit = canEditWorkspaceContent(session);
  return (
    <UsersView
      key={JSON.stringify([session.user.id, session.workspace.id, canEdit])}
      canEdit={canEdit}
    />
  );
}
