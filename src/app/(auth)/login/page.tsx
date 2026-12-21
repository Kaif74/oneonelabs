import { redirect } from "next/navigation";
import { AuthForm } from "@/components/auth/auth-form";
import {
  authContinuation,
  protectedReturnTo,
  SESSION_UNAVAILABLE_PATH,
} from "@/lib/auth-navigation";
import { getServerAuthSession } from "@/lib/oneone-api-server";

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ returnTo?: string | string[] }>;
}) {
  const [{ returnTo }, auth] = await Promise.all([searchParams, getServerAuthSession()]);
  const target = protectedReturnTo(returnTo) ?? "/";
  if (auth.session?.authMode === "session") redirect(target);
  if (auth.status === "unavailable") {
    redirect(authContinuation(SESSION_UNAVAILABLE_PATH, target));
  }

  return <AuthForm returnTo={target} />;
}
