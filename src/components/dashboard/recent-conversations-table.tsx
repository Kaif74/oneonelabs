"use client";

import Link from "next/link";
import { Badge } from "@astryxdesign/core/Badge";
import { Table, type TableColumn } from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { ChannelBadge } from "@/components/common/channel";
import type { Conversation } from "@/lib/types";
import { formatCurrency, formatDuration } from "@/lib/utils";

const outcomeVariant: Record<
  string,
  "success" | "neutral" | "info" | "warning" | "error" | "purple"
> = {
  Booked: "success",
  Resolved: "neutral",
  Info: "info",
  Escalated: "warning",
  Abandoned: "error",
  "Demo booked": "purple",
  "Not qualified": "neutral",
};

export type ConversationRow = { id: string; conversation: Conversation };

const columns: TableColumn<ConversationRow>[] = [
  {
    key: "user",
    header: "User",
    renderCell: (row) => {
      const conversation = row.conversation;
      const initials = conversation.userName
        .split(" ")
        .map((part) => part[0])
        .join("");
      return (
        <Link
          href={`/agents/${conversation.agentId}/conversations`}
          className="flex items-center gap-2.5"
        >
          <span className="grid size-6 place-items-center rounded-full bg-surface-strong text-[9px] font-semibold text-muted-foreground">
            {initials}
          </span>
          <span className="min-w-0">
            <span className="block truncate text-xs font-medium hover:underline">
              {conversation.userName}
            </span>
            <span className="block truncate font-mono text-[10px] text-subtle-foreground">
              {conversation.id}
            </span>
          </span>
        </Link>
      );
    },
  },
  {
    key: "agent",
    header: "Agent",
    renderCell: (row) => <Text type="supporting">{row.conversation.agentName}</Text>,
  },
  {
    key: "channel",
    header: "Channel",
    renderCell: (row) => <ChannelBadge channel={row.conversation.channel} />,
  },
  {
    key: "outcome",
    header: "Outcome",
    renderCell: (row) => (
      <Badge
        variant={outcomeVariant[row.conversation.outcome] ?? "neutral"}
        label={row.conversation.outcome}
      />
    ),
  },
  {
    key: "duration",
    header: "Duration",
    align: "end",
    renderCell: (row) => (
      <Text type="code">{formatDuration(row.conversation.durationSec)}</Text>
    ),
  },
  {
    key: "cost",
    header: "Cost",
    align: "end",
    renderCell: (row) => (
      <Text type="code">{formatCurrency(row.conversation.cost)}</Text>
    ),
  },
  {
    key: "started",
    header: "Started",
    align: "end",
    renderCell: (row) => <Text type="supporting">{row.conversation.startedAt}</Text>,
  },
];

export function RecentConversationsTable({ rows }: { rows: ConversationRow[] }) {
  return (
    <Table
      data={rows}
      columns={columns}
      idKey="id"
      density="compact"
      hasHover
      emptyState="No conversations yet."
    />
  );
}
