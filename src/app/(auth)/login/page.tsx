import { redirect } from "next/navigation";
import { AuthForm } from "@/components/auth/auth-form";
import { getServerAuthSession } from "@/lib/oneone-api-server";

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ mode?: string }>;
}) {
  const [{ session }, params] = await Promise.all([
    getServerAuthSession(),
    searchParams,
  ]);
  if (session?.authMode === "session") redirect("/");

  return (
    <AuthForm initialMode={params.mode === "register" ? "register" : "login"} />
  );
}
