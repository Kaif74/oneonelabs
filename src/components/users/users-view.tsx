"use client";

import * as React from "react";
import {
  Download,
  Mail,
  MessageSquare,
  MoreHorizontal,
  Search,
  UserRound,
} from "lucide-react";
import { toast } from "sonner";
import type { EndUser } from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { ChannelBadge } from "@/components/common/channel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { endUsers, conversations } from "@/lib/mock-data";
import { cn } from "@/lib/utils";

const sentimentStyles = {
  positive: "bg-success-soft text-success",
  neutral: "bg-surface-strong text-muted-foreground",
  negative: "bg-danger-soft text-danger",
};

export function UsersView() {
  const [query, setQuery] = React.useState("");
  const [channel, setChannel] = React.useState("all");
  const [selected, setSelected] = React.useState<EndUser | null>(null);

  const filtered = endUsers.filter((user) => {
    const matchesQuery = `${user.name} ${user.email} ${user.tags.join(" ")}`
      .toLowerCase()
      .includes(query.toLowerCase());
    const matchesChannel = channel === "all" || user.channel === channel;
    return matchesQuery && matchesChannel;
  });

  const totalConversations = endUsers.reduce((sum, user) => sum + user.conversations, 0);
  const selectedConversations = selected
    ? conversations.filter((conversation) => conversation.userName === selected.name)
    : [];

  return (
    <PageShell>
      <PageHeader
        title="Users"
        description="People who have talked to your agents, with cross-channel history."
        actions={
          <Button
            variant="secondary"
            size="sm"
            onClick={() => toast.success("User export queued (mock)")}
          >
            <Download className="size-3.5" /> Export
          </Button>
        }
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Total users", value: endUsers.length, detail: "identified callers" },
          { label: "New this week", value: 12, detail: "+18% vs. last week" },
          { label: "Returning", value: "34%", detail: "2+ conversations" },
          { label: "Conversations", value: totalConversations, detail: "across all users" },
        ].map((stat) => (
          <div key={stat.label} className="bg-surface px-4 py-3.5">
            <div className="text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
              {stat.label}
            </div>
            <div className="mt-1 text-xl font-semibold tracking-[-0.03em]">{stat.value}</div>
            <div className="mt-0.5 text-[10px] text-muted-foreground">{stat.detail}</div>
          </div>
        ))}
      </div>

      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="relative min-w-[220px] flex-1 sm:max-w-[340px]">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search users..."
            className="h-8 pl-8 text-xs"
          />
        </div>
        <Select value={channel} onValueChange={setChannel}>
          <SelectTrigger className="h-8 w-auto min-w-[130px] text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All channels</SelectItem>
            <SelectItem value="Web">Web</SelectItem>
            <SelectItem value="Phone">Phone</SelectItem>
            <SelectItem value="WhatsApp">WhatsApp</SelectItem>
            <SelectItem value="SMS">SMS</SelectItem>
          </SelectContent>
        </Select>
        <span className="ml-auto text-[10px] text-subtle-foreground">
          {filtered.length} users
        </span>
      </div>

      <Card className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px] text-left">
            <thead>
              <tr className="border-b border-border bg-surface-subtle/60 text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
                <th className="px-4 py-2.5 font-medium">User</th>
                <th className="px-3 py-2.5 font-medium">Channel</th>
                <th className="px-3 py-2.5 font-medium">Conversations</th>
                <th className="px-3 py-2.5 font-medium">Sentiment</th>
                <th className="px-3 py-2.5 font-medium">Tags</th>
                <th className="px-3 py-2.5 font-medium">Last seen</th>
                <th className="w-10 px-3 py-2.5" />
              </tr>
            </thead>
            <tbody>
              {filtered.map((user) => (
                <tr
                  key={user.id}
                  onClick={() => setSelected(user)}
                  className="group cursor-pointer border-b border-border last:border-0 hover:bg-surface-subtle/50"
                >
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-2.5">
                      <span className="grid size-8 shrink-0 place-items-center rounded-full bg-[linear-gradient(145deg,#f6f5f0,#e9e7df)] text-[10px] font-semibold text-muted-foreground">
                        {user.name
                          .split(" ")
                          .map((part) => part[0])
                          .join("")}
                      </span>
                      <div className="min-w-0">
                        <div className="text-xs font-medium group-hover:underline">{user.name}</div>
                        <div className="truncate text-[10px] text-subtle-foreground">
                          {user.email}
                        </div>
                      </div>
                    </div>
                  </td>
                  <td className="px-3 py-3">
                    <ChannelBadge channel={user.channel} />
                  </td>
                  <td className="px-3 py-3 font-mono text-[11px] text-muted-foreground">
                    {user.conversations}
                  </td>
                  <td className="px-3 py-3">
                    <span
                      className={cn(
                        "inline-flex rounded px-1.5 py-0.5 text-[10px] font-medium capitalize",
                        sentimentStyles[user.sentiment]
                      )}
                    >
                      {user.sentiment}
                    </span>
                  </td>
                  <td className="px-3 py-3">
                    <div className="flex flex-wrap gap-1">
                      {user.tags.slice(0, 2).map((tag) => (
                        <Badge key={tag} variant="outline">
                          {tag}
                        </Badge>
                      ))}
                    </div>
                  </td>
                  <td className="px-3 py-3 text-[10px] text-subtle-foreground">{user.lastSeen}</td>
                  <td className="px-3 py-3">
                    <button
                      type="button"
                      className="grid size-7 place-items-center rounded-md text-muted-foreground opacity-0 transition hover:bg-surface-strong group-hover:opacity-100"
                      aria-label="User actions"
                    >
                      <MoreHorizontal className="size-4" />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {filtered.length === 0 ? (
          <div className="px-4 py-12 text-center text-xs text-muted-foreground">
            No users match that search.
          </div>
        ) : null}
      </Card>

      <Sheet open={Boolean(selected)} onOpenChange={(open) => !open && setSelected(null)}>
        <SheetContent>
          {selected ? (
            <div className="flex h-full flex-col">
              <div className="border-b border-border px-5 py-5 pr-12">
                <div className="flex items-center gap-3">
                  <span className="grid size-12 place-items-center rounded-full bg-[linear-gradient(145deg,#f6f5f0,#e9e7df)] text-sm font-semibold text-muted-foreground">
                    {selected.name
                      .split(" ")
                      .map((part) => part[0])
                      .join("")}
                  </span>
                  <div>
                    <SheetTitle className="text-sm font-semibold">{selected.name}</SheetTitle>
                    <SheetDescription className="flex items-center gap-1.5">
                      <Mail className="size-3" /> {selected.email}
                    </SheetDescription>
                  </div>
                </div>
                <div className="mt-4 flex flex-wrap gap-1.5">
                  <Badge variant="outline">{selected.channel}</Badge>
                  <Badge
                    variant={
                      selected.sentiment === "positive"
                        ? "success"
                        : selected.sentiment === "negative"
                          ? "danger"
                          : "neutral"
                    }
                  >
                    {selected.sentiment}
                  </Badge>
                  {selected.tags.map((tag) => (
                    <Badge key={tag} variant="outline">
                      {tag}
                    </Badge>
                  ))}
                </div>
              </div>
              <div className="flex-1 space-y-5 overflow-y-auto px-5 py-5">
                <div className="grid grid-cols-3 gap-2">
                  {[
                    { label: "Conversations", value: selected.conversations },
                    { label: "Last seen", value: selected.lastSeen.split(",")[1]?.trim() ?? "Today" },
                    { label: "Sentiment", value: selected.sentiment },
                  ].map((stat) => (
                    <div key={stat.label} className="rounded-lg border border-border bg-surface-subtle p-2.5">
                      <div className="text-[9px] uppercase tracking-wider text-subtle-foreground">
                        {stat.label}
                      </div>
                      <div className="mt-0.5 truncate text-[11px] font-semibold capitalize">
                        {stat.value}
                      </div>
                    </div>
                  ))}
                </div>
                <div>
                  <h3 className="mb-2 flex items-center gap-1.5 text-xs font-semibold">
                    <MessageSquare className="size-3.5" /> Recent conversations
                  </h3>
                  <div className="space-y-2">
                    {selectedConversations.length > 0 ? (
                      selectedConversations.map((conversation) => (
                        <div
                          key={conversation.id}
                          className="rounded-lg border border-border px-3 py-2.5"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <Badge variant="neutral">{conversation.outcome}</Badge>
                            <span className="text-[9px] text-subtle-foreground">
                              {conversation.startedAt}
                            </span>
                          </div>
                          <p className="mt-1.5 text-[10px] leading-relaxed text-muted-foreground">
                            {conversation.summary}
                          </p>
                        </div>
                      ))
                    ) : (
                      <div className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-[10px] text-subtle-foreground">
                        No conversation transcripts in the mock data for this user.
                      </div>
                    )}
                  </div>
                </div>
                <div className="rounded-lg border border-border bg-surface-subtle p-3">
                  <div className="flex items-center gap-1.5 text-[10px] font-medium">
                    <UserRound className="size-3" /> Identity
                  </div>
                  <p className="mt-1 text-[10px] leading-relaxed text-muted-foreground">
                    Users are stitched across calls, web, and messaging by email or verified
                    phone number. Anonymous sessions are not merged.
                  </p>
                </div>
              </div>
            </div>
          ) : null}
        </SheetContent>
      </Sheet>
    </PageShell>
  );
}
