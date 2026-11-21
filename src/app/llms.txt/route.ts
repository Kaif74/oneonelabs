import type { NextRequest } from "next/server";

export const dynamic = "force-dynamic";

/**
 * Coding-agent discovery file. Points agents at the installed reference and
 * explains the credentials they receive.
 */
export function GET(request: NextRequest) {
  const origin = request.nextUrl.origin;
  const body = `# OneOne Labs Developer API

> The supported HTTP API for OneOne voice and chat agents. All routes are under
> /api/v1 and require a scoped API key sent as "Authorization: Bearer oneone_sk_...".

## Start here
- [Developer API hub](${origin}/developers): scopes, quickstart, and the tested recipe
- [OpenAPI reference](${origin}/api/v1/openapi.json): every supported operation with its required scope
- [Webhook event catalog](${origin}/api/v1/webhooks/events): lifecycle events you can subscribe to

## Authentication
- Create a scoped key in Settings -> Developers -> API keys. The default Agent
  Builder preset lasts seven days.
- Send the secret on every request. Never print or commit it.
- A 403 names the missing scope. Operations not in the OpenAPI reference are not
  part of the developer surface and are refused for scoped keys.

## Conventions
- Pagination: "limit" (1-200) and "offset"; responses include "items" and "total".
- Errors are JSON with a "detail" string.
- Publishing and scripted test execution are opt-in scopes ("agents:publish",
  "tests:run"); the Agent Builder preset does not include them.
- Key management, workspace switching, account changes, team administration,
  licensing, and webhook signing secrets require an interactive session.
`;
  return new Response(body, {
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "public, max-age=300",
    },
  });
}
