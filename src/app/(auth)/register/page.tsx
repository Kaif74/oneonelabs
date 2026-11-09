import { redirect } from "next/navigation";
import { AuthForm } from "@/components/auth/auth-form";
import { getServerAuthSession } from "@/lib/oneone-api-server";

export default async function RegisterPage() {
  const { session } = await getServerAuthSession();
  if (session?.authMode === "session") redirect("/");

  return <AuthForm mode="register" />;
}
