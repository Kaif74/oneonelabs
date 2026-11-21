"use client";

import * as React from "react";
import { Check, Copy, ExternalLink, Loader2 } from "lucide-react";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

const REPO_DOC = "https://github.com/Kaif74/oneonelabs/blob/main/docs/DEVELOPER_API.md";

const QUICKSTART = `# List agents with a scoped bearer key
export ONEONE_BASE_URL="http://localhost:8000"
export ONEONE_API_KEY="oneone_sk_..."

curl -sS "$ONEONE_BASE_URL/api/v1/agents?limit=5" \\
  -H "Authorization: Bearer $ONEONE_API_KEY"`;

const RECIPE = `BASE="$ONEONE_BASE_URL/api/v1"
auth=(-H "Authorization: Bearer $ONEONE_API_KEY" -H "Content-Type: application/json")

# 1. Create a draft agent (agents:write)
AGENT_ID=$(curl -sS "\${auth[@]}" -X POST "$BASE/agents" \\
  -d '{"name":"Release Agent","description":"created by a coding agent"}' \\
  | python -c 'import sys,json;print(json.load(sys.stdin)["id"])')

# 2. Save a branching workflow (workflow:write)
curl -sS "\${auth[@]}" -X PUT "$BASE/agents/$AGENT_ID/workflow" -d '{
  "schema_version": 2,
  "nodes": [
    {"id":"start","kind":"trigger","title":"Start","config":{}},
    {"id":"decide","kind":"logic","title":"Intent","config":{"condition":"book or question"}},
    {"id":"book","kind":"agent","title":"Book","config":{"instructions":"Book the room."}},
    {"id":"answer","kind":"agent","title":"Answer","config":{"instructions":"Answer the question."}},
    {"id":"end","kind":"end","title":"End","config":{}}
  ],
  "edges": [
    {"id":"e1","from":"start","to":"decide"},
    {"id":"e2","from":"decide","to":"book","priority":2},
    {"id":"e3","from":"decide","to":"answer","priority":1},
    {"id":"e4","from":"book","to":"end"},
    {"id":"e5","from":"answer","to":"end"}
  ]
}' >/dev/null

# 3. Read it back (workflow:read)
curl -sS "\${auth[@]}" "$BASE/agents/$AGENT_ID/workflow"

# 4. Create and run a scripted test with a tool fixture (tests:write, tests:run)
curl -sS "\${auth[@]}" -X POST "$BASE/tests" -d "{
  \\"id\\": \\"test_release\\",
  \\"agent_id\\": \\"$AGENT_ID\\",
  \\"name\\": \\"Greeting\\",
  \\"scenario\\": [\\"Hello there\\"],
  \\"success_criteria\\": [\\"help\\"],
  \\"tool_fixtures\\": {\\"lookup_reservation\\": {\\"status\\":\\"success\\",\\"result\\":{\\"found\\":true}}}
}"
curl -sS "\${auth[@]}" -X POST "$BASE/tests/test_release/run" -d '{"target":"draft"}'

# 5. Publish when authorized (agents:publish)
curl -sS "\${auth[@]}" -X POST "$BASE/agents/$AGENT_ID/publish" -d '{"label":"v1"}'`;

const AGENT_PROMPT = `You are working against the OneOne Labs Developer API.

- Base URL: $ONEONE_BASE_URL (all routes are under /api/v1)
- Auth: send "Authorization: Bearer $ONEONE_API_KEY" on every request
- Reference: read $ONEONE_BASE_URL/llms.txt and $ONEONE_BASE_URL/api/v1/openapi.json
- Every operation requires a named scope; a 403 names the missing scope.
- Do not call operations that are not in the reference. Never print the key.

Task: create a draft agent, replace its workflow with a branching graph,
run the scripted tests, and publish only if the key holds agents:publish.`;

const PYTHON = `import os
import requests

BASE = os.environ["ONEONE_BASE_URL"].rstrip("/")
HEADERS = {"Authorization": f"Bearer {os.environ['ONEONE_API_KEY']}"}

agent = requests.post(
    f"{BASE}/api/v1/agents",
    headers=HEADERS,
    json={"name": "Python Agent", "description": "from the docs"},
    timeout=15,
)
agent.raise_for_status()
print(agent.json()["id"])`;

const RECEIVER = `# receiver.py - verify the signature over the raw body, then dedupe.
import hashlib, hmac, json, os, time

SECRET = os.environ["ONEONE_WEBHOOK_SECRET"].encode()
SEEN: set[str] = set()

def verify_and_handle(raw: bytes, signature_header: str) -> dict:
    parts = dict(p.split("=", 1) for p in signature_header.split(","))
    timestamp, provided = int(parts["t"]), parts["v1"]
    if abs(time.time() - timestamp) > 300:          # reject stale deliveries
        raise ValueError("stale webhook")
    expected = hmac.new(SECRET, f"{timestamp}.{raw.decode()}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, provided):
        raise ValueError("bad signature")
    envelope = json.loads(raw)
    if envelope["id"] in SEEN:                       # idempotent replay guard
        return envelope
    SEEN.add(envelope["id"])
    return envelope`;

const COVERAGE: { area: string; status: "available" | "planned" | "interactive-only"; detail: string }[] = [
  { area: "Agents, drafts, versions", status: "available", detail: "agents:read, agents:write" },
  { area: "Agent workflow (read/replace)", status: "available", detail: "workflow:read, workflow:write" },
  { area: "Procedures and guardrails", status: "available", detail: "procedures:*, guardrails:*" },
  { area: "Tools and attachments", status: "available", detail: "tools:read, tools:write" },
  { area: "Provider connection bindings", status: "available", detail: "connections:read, connections:write" },
  { area: "Scripted tests", status: "available", detail: "tests:read, tests:write, tests:run" },
  { area: "Publishing releases", status: "available", detail: "agents:publish" },
  { area: "Webhook subscriptions", status: "available", detail: "webhooks:read, webhooks:write" },
  { area: "Knowledge and indexing", status: "planned", detail: "not yet exposed to keys" },
  { area: "Provider and number configuration", status: "interactive-only", detail: "credentials stay in the console" },
  { area: "Campaigns and dispatch", status: "planned", detail: "not yet exposed to keys" },
  { area: "Live calls and dialing", status: "interactive-only", detail: "excluded from scoped keys" },
  { area: "Recordings and exports", status: "interactive-only", detail: "excluded from scoped keys" },
  { area: "Analytics", status: "planned", detail: "not yet exposed to keys" },
  { area: "Durable webhook delivery", status: "planned", detail: "delivery is synchronous today" },
];

function CopyButton({ value }: { value: string }) {
  const [copied, setCopied] = React.useState(false);
  return (
    <button
      type="button"
      className="flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-muted-foreground transition hover:bg-surface-strong hover:text-foreground"
      onClick={() => {
        void navigator.clipboard.writeText(value).then(() => {
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1500);
        });
      }}
    >
      {copied ? <Check className="size-3" /> : <Copy className="size-3" />}
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

function Code({ title, value }: { title: string; value: string }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border">
      <div className="flex items-center justify-between border-b border-border bg-surface-subtle px-3 py-1.5">
        <span className="font-mono text-[10px] text-muted-foreground">{title}</span>
        <CopyButton value={value} />
      </div>
      <pre className="overflow-x-auto px-3 py-3 text-[11px] leading-relaxed">
        <code className="font-mono">{value}</code>
      </pre>
    </div>
  );
}

function Section({ title, description, children }: { title: string; description?: string; children: React.ReactNode }) {
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>{title}</CardTitle>
          {description ? <CardDescription>{description}</CardDescription> : null}
        </div>
      </CardHeader>
      <CardContent className="space-y-3">{children}</CardContent>
    </Card>
  );
}

interface OpenApiOperation {
  "x-oneone-scope"?: string;
  "x-oneone-any-key"?: boolean;
  summary?: string;
}
interface OpenApiState {
  operations: { method: string; path: string; scope: string | null; summary: string }[];
  error: string | null;
  loading: boolean;
}

export function DeveloperHub() {
  const [openapi, setOpenapi] = React.useState<OpenApiState>({
    operations: [],
    error: null,
    loading: true,
  });

  React.useEffect(() => {
    let active = true;
    fetch("/api/v1/openapi.json", { cache: "no-store" })
      .then((response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return response.json();
      })
      .then((schema: { paths: Record<string, Record<string, OpenApiOperation>> }) => {
        if (!active) return;
        const operations = Object.entries(schema.paths).flatMap(([path, methods]) =>
          Object.entries(methods).map(([method, operation]) => ({
            method: method.toUpperCase(),
            path,
            scope: operation["x-oneone-scope"] ?? null,
            summary: operation.summary ?? "",
          }))
        );
        setOpenapi({ operations, error: null, loading: false });
      })
      .catch((cause: unknown) => {
        if (!active) return;
        setOpenapi({
          operations: [],
          error: cause instanceof Error ? cause.message : "Could not load the reference.",
          loading: false,
        });
      });
    return () => {
      active = false;
    };
  }, []);

  return (
    <PageShell narrow>
      <PageHeader
        title="Developer API"
        description="Build agents, workflows, tests, and webhook integrations against OneOne with scoped API keys."
        actions={
          <a
            href={REPO_DOC}
            target="_blank"
            rel="noreferrer"
            className="flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1.5 text-[11px] font-medium transition hover:border-border-strong"
          >
            GitHub docs <ExternalLink className="size-3.5" />
          </a>
        }
      />

      <div className="space-y-4">
        <Section
          title="Get a key"
          description="An administrator creates a scoped key in Settings → Developers → API keys."
        >
          <ol className="list-decimal space-y-1.5 pl-4 text-[11px] leading-relaxed text-muted-foreground">
            <li>Open Settings → Developers → API keys and create a key. The default Agent Builder preset lasts seven days and is enough to draft agents and workflows.</li>
            <li>Copy the secret once, then store it in your coding agent&apos;s secret store as <code className="font-mono">ONEONE_API_KEY</code>.</li>
            <li>Set <code className="font-mono">ONEONE_BASE_URL</code> to the installation URL, for example <code className="font-mono">https://oneone.example.com</code>.</li>
            <li>Add <code className="font-mono">agents:publish</code> or <code className="font-mono">tests:run</code> only when the agent must ship a release.</li>
          </ol>
          <p className="text-[11px] leading-relaxed text-muted-foreground">
            Every request sends <code className="font-mono">Authorization: Bearer &lt;key&gt;</code>.
            Keys are scope-checked, expiry-checked, and attributed to the key id in the automation
            audit trail.
          </p>
        </Section>

        <Section title="First request" description="List agents with the key you just created.">
          <Code title="bash" value={QUICKSTART} />
        </Section>

        <Section
          title="Tested recipe"
          description="Create a draft, save and read back a branching workflow, run a scripted test, then publish."
        >
          <div className="flex flex-wrap gap-1.5">
            {["agents:write", "workflow:read", "workflow:write", "tests:write", "tests:run", "agents:publish"].map(
              (scope) => (
                <span
                  key={scope}
                  className="rounded bg-surface-strong px-1.5 py-0.5 font-mono text-[9px] text-muted-foreground"
                >
                  {scope}
                </span>
              )
            )}
          </div>
          <Code title="bash" value={RECIPE} />
        </Section>

        <Section title="Coding-agent prompt" description="Paste this into a coding agent after storing the key.">
          <Code title="prompt.txt" value={AGENT_PROMPT} />
        </Section>

        <Section title="Python example">
          <Code title="quickstart.py" value={PYTHON} />
        </Section>

        <Section
          title="Errors, pagination, jobs, and charges"
          description="What to expect from a supported operation."
        >
          <ul className="space-y-1.5 text-[11px] leading-relaxed text-muted-foreground">
            <li><strong className="text-foreground">Errors.</strong> <code className="font-mono">401</code> means the key is missing, expired, or revoked. <code className="font-mono">403</code> names the missing scope or says the operation is not part of the developer surface. <code className="font-mono">404</code> means the resource is not in this key&apos;s workspace. <code className="font-mono">422</code> includes field-level validation messages.</li>
            <li><strong className="text-foreground">Pagination.</strong> List endpoints accept <code className="font-mono">limit</code> (1–200) and <code className="font-mono">offset</code>, and return <code className="font-mono">items</code>, <code className="font-mono">total</code>, <code className="font-mono">limit</code>, and <code className="font-mono">offset</code>.</li>
            <li><strong className="text-foreground">Idempotency.</strong> Agent and test creates accept a caller-supplied <code className="font-mono">id</code>; reusing it returns <code className="font-mono">409</code>. Workflow replacement (<code className="font-mono">PUT …/workflow</code>) is naturally idempotent. There is no request-id idempotency key yet.</li>
            <li><strong className="text-foreground">Long-running work.</strong> Knowledge indexing and campaign dispatch run asynchronously and are not part of the scoped surface yet. When they are added, callers will poll the job resource rather than block the request.</li>
            <li><strong className="text-foreground">Provider charges.</strong> Publishing freezes configuration but does not place calls. Scripted test execution uses the installation or bound provider and can incur model cost; live dialing and campaign dispatch always require the console.</li>
          </ul>
        </Section>

        <Section
          title="Webhooks"
          description="Subscribe to lifecycle events, deliver a test event, and read delivery history."
        >
          <p className="text-[11px] leading-relaxed text-muted-foreground">
            Lifecycle events fire when a conversation starts or ends, a tool succeeds or fails, a
            channel is created, a campaign completes, a test fails, or a contact is created. They
            are distinct from HTTP tools called during a conversation: tools are synchronous
            request/response calls the agent makes, while webhooks are asynchronous notifications
            OneOne sends to your endpoint.
          </p>
          <ul className="space-y-1.5 text-[11px] leading-relaxed text-muted-foreground">
            <li><code className="font-mono">GET /api/v1/webhooks/events</code> — discover the event catalog.</li>
            <li><code className="font-mono">GET /api/v1/webhooks</code> / <code className="font-mono">POST /api/v1/webhooks</code> — list and create subscriptions (<code className="font-mono">webhooks:read</code>, <code className="font-mono">webhooks:write</code>).</li>
            <li><code className="font-mono">POST /api/v1/webhooks/&#123;id&#125;/test</code> — send a signed test delivery.</li>
            <li><code className="font-mono">GET /api/v1/webhooks/&#123;id&#125;/deliveries</code> — read delivery history.</li>
            <li>Signing-secret read and rotation are interactive-only; a scoped key never sees the secret.</li>
          </ul>
          <Code title="receiver.py" value={RECEIVER} />
          <p className="text-[11px] leading-relaxed text-muted-foreground">
            Delivery is synchronous today: OneOne posts the event and retries a failed delivery up
            to the subscription&apos;s <code className="font-mono">max_retries</code> times (0–5)
            with exponential backoff on <code className="font-mono">5xx</code>,{" "}
            <code className="font-mono">429</code>, and network errors. Destination controls are
            re-checked at delivery time. A durable delivery queue is planned.
          </p>
        </Section>

        <Section
          title="Supported operations"
          description="Generated from the installed routes; internal worker, carrier-callback, and public routes are omitted."
        >
          {openapi.loading ? (
            <div className="flex items-center gap-2 py-4 text-[11px] text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin" /> Loading reference...
            </div>
          ) : openapi.error ? (
            <p className="text-[11px] text-danger">
              Could not load the reference ({openapi.error}). See{" "}
              <code className="font-mono">/api/v1/openapi.json</code>.
            </p>
          ) : (
            <div className="overflow-x-auto rounded-lg border border-border">
              <table className="w-full min-w-[560px] text-left">
                <thead>
                  <tr className="border-b border-border bg-surface-subtle/60 text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
                    <th className="px-3 py-2 font-medium">Method</th>
                    <th className="px-3 py-2 font-medium">Path</th>
                    <th className="px-3 py-2 font-medium">Scope</th>
                  </tr>
                </thead>
                <tbody>
                  {openapi.operations.map((operation) => (
                    <tr key={`${operation.method} ${operation.path}`} className="border-b border-border last:border-0">
                      <td className="px-3 py-2 font-mono text-[10px] text-muted-foreground">{operation.method}</td>
                      <td className="px-3 py-2 font-mono text-[10px]">{operation.path}</td>
                      <td className="px-3 py-2">
                        {operation.scope ? (
                          <code className="font-mono text-[10px] text-muted-foreground">{operation.scope}</code>
                        ) : (
                          <span className="text-[10px] text-subtle-foreground">any key</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Section>

        <Section
          title="Coverage inventory"
          description="What is available now, planned next, or intentionally interactive-only."
        >
          <div className="overflow-x-auto rounded-lg border border-border">
            <table className="w-full min-w-[560px] text-left">
              <thead>
                <tr className="border-b border-border bg-surface-subtle/60 text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
                  <th className="px-3 py-2 font-medium">Area</th>
                  <th className="px-3 py-2 font-medium">Status</th>
                  <th className="px-3 py-2 font-medium">Notes</th>
                </tr>
              </thead>
              <tbody>
                {COVERAGE.map((row) => (
                  <tr key={row.area} className="border-b border-border last:border-0">
                    <td className="px-3 py-2 text-[11px]">{row.area}</td>
                    <td className="px-3 py-2">
                      <Badge
                        variant={
                          row.status === "available"
                            ? "success"
                            : row.status === "planned"
                              ? "warning"
                              : "outline"
                        }
                      >
                        {row.status}
                      </Badge>
                    </td>
                    <td className="px-3 py-2 text-[10px] text-muted-foreground">{row.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Section>

        <Section title="Machine-readable references">
          <div className="grid gap-2 sm:grid-cols-2">
            <a
              href="/llms.txt"
              target="_blank"
              rel="noreferrer"
              className="flex items-center justify-between rounded-lg border border-border px-3 py-2.5 font-mono text-[11px] transition hover:border-border-strong"
            >
              /llms.txt <ExternalLink className="size-3.5 text-muted-foreground" />
            </a>
            <a
              href="/api/v1/openapi.json"
              target="_blank"
              rel="noreferrer"
              className="flex items-center justify-between rounded-lg border border-border px-3 py-2.5 font-mono text-[11px] transition hover:border-border-strong"
            >
              /api/v1/openapi.json <ExternalLink className="size-3.5 text-muted-foreground" />
            </a>
          </div>
        </Section>
      </div>
    </PageShell>
  );
}
