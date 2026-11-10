import { Badge } from "@/components/ui/badge";
import type {
  AgentStatus,
  DocumentStatus,
  KnowledgeJobStatus,
  TestStatus,
} from "@/lib/types";

const statusMap: Record<
  AgentStatus,
  { label: string; variant: "success" | "neutral" | "warning" }
> = {
  active: { label: "Active", variant: "success" },
  draft: { label: "Draft", variant: "neutral" },
  paused: { label: "Paused", variant: "warning" },
};

export function AgentStatusBadge({
  status,
  dot = true,
}: {
  status: AgentStatus;
  dot?: boolean;
}) {
  const item = statusMap[status];
  return (
    <Badge variant={item.variant} dot={dot}>
      {item.label}
    </Badge>
  );
}

const docMap: Record<
  DocumentStatus,
  { label: string; variant: "success" | "warning" | "danger" }
> = {
  indexed: { label: "Indexed", variant: "success" },
  processing: { label: "Indexing", variant: "warning" },
  failed: { label: "Failed", variant: "danger" },
};

export function DocumentStatusBadge({ status }: { status: DocumentStatus }) {
  const item = docMap[status];
  return (
    <Badge variant={item.variant} dot>
      {item.label}
    </Badge>
  );
}

const jobMap: Record<
  KnowledgeJobStatus,
  { label: string; variant: "success" | "neutral" | "warning" | "danger" }
> = {
  queued: { label: "Queued", variant: "neutral" },
  running: { label: "Running", variant: "warning" },
  completed: { label: "Completed", variant: "success" },
  failed: { label: "Failed", variant: "danger" },
};

export function KnowledgeJobStatusBadge({ status }: { status: KnowledgeJobStatus }) {
  const item = jobMap[status];
  return (
    <Badge variant={item.variant} dot>
      {item.label}
    </Badge>
  );
}

const testMap: Record<
  TestStatus,
  { label: string; variant: "success" | "danger" | "neutral" }
> = {
  passed: { label: "Passed", variant: "success" },
  failed: { label: "Failed", variant: "danger" },
  not_run: { label: "Not run", variant: "neutral" },
};

export function TestStatusBadge({ status }: { status: TestStatus }) {
  const item = testMap[status];
  return (
    <Badge variant={item.variant} dot>
      {item.label}
    </Badge>
  );
}
