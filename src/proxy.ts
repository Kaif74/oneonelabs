import { NextResponse, type NextRequest } from "next/server";
import { PROTECTED_TARGET_HEADER, protectedReturnTo } from "./lib/auth-navigation";

export function proxy(request: NextRequest) {
  const headers = new Headers(request.headers);
  headers.delete(PROTECTED_TARGET_HEADER);
  const { pathname, searchParams } = request.nextUrl;
  const query = new URLSearchParams(searchParams);
  query.delete("_rsc");
  const search = query.toString();
  const target =
    protectedReturnTo(search ? `${pathname}?${search}` : pathname) ?? protectedReturnTo(pathname);
  if (target) headers.set(PROTECTED_TARGET_HEADER, target);
  return NextResponse.next({ request: { headers } });
}

export const config = {
  matcher: ["/((?!api(?:/|$)|_next(?:/|$)|.*\\.[^/]+$).*)"],
};
