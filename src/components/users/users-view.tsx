"use client";

import * as React from "react";
import {
  AlertTriangle,
  Download,
  Loader2,
  Mail,
  MoreHorizontal,
  Phone,
  Plus,
  Search,
  Trash2,
  UserRound,
} from "lucide-react";
import { toast } from "sonner";
import type { EndUser } from "@/lib/types";
import {
  createEndUser,
  deleteEndUser,
  listEndUsers,
} from "@/lib/oneone-api";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Field, Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";

function initials(name: string): string {
  return name
    .split(" ")
    .filter(Boolean)
    .map((part) => part[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();
}

function formatDate(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function csvValue(value: string): string {
  return `"${value.replaceAll('"', '""')}"`;
}

export function UsersView() {
  const fieldIds = React.useId();
  const [users, setUsers] = React.useState<EndUser[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [query, setQuery] = React.useState("");
  const [selected, setSelected] = React.useState<EndUser | null>(null);
  const [dialogOpen, setDialogOpen] = React.useState(false);
  const [form, setForm] = React.useState({ name: "", email: "", phone: "", tags: "" });
  const [saving, setSaving] = React.useState(false);
  const [deletingId, setDeletingId] = React.useState<string | null>(null);

  const refresh = React.useCallback(async () => {
    setLoading(true);
    try {
      setUsers(await listEndUsers());
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load users.");
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void refresh();
  }, [refresh]);

  const filtered = users.filter((user) =>
    `${user.name} ${user.email} ${user.phone} ${user.tags.join(" ")}`
      .toLowerCase()
      .includes(query.toLowerCase())
  );

  const weekAgo = Date.now() - 7 * 24 * 60 * 60 * 1000;
  const newThisWeek = users.filter((user) => {
    const created = new Date(user.createdAt).getTime();
    return !Number.isNaN(created) && created >= weekAgo;
  }).length;
  const withEmail = users.filter((user) => user.email).length;
  const withPhone = users.filter((user) => user.phone).length;

  async function submit() {
    if (!form.name.trim()) {
      toast.error("Give the user a name.");
      return;
    }
    setSaving(true);
    try {
      await createEndUser({
        name: form.name.trim(),
        email: form.email.trim(),
        phone: form.phone.trim(),
        tags: form.tags
          .split(",")
          .map((tag) => tag.trim())
          .filter(Boolean),
      });
      toast.success("User created");
      setDialogOpen(false);
      setForm({ name: "", email: "", phone: "", tags: "" });
      await refresh();
    } catch (cause) {
      toast.error("Could not create user", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setSaving(false);
    }
  }

  async function remove(user: EndUser) {
    setDeletingId(user.id);
    try {
      await deleteEndUser(user.id);
      setUsers((current) => current.filter((item) => item.id !== user.id));
      setSelected(null);
      toast.success("User deleted");
    } catch (cause) {
      toast.error("Could not delete user", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setDeletingId(null);
    }
  }

  function exportCsv() {
    const header = ["name", "email", "phone", "tags", "first_seen_at", "last_seen_at"];
    const rows = filtered.map((user) =>
      [
        user.name,
        user.email,
        user.phone,
        user.tags.join("|"),
        user.firstSeenAt,
        user.lastSeenAt,
      ]
        .map(csvValue)
        .join(",")
    );
    const blob = new Blob([[header.join(","), ...rows].join("\n")], {
      type: "text/csv;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "oneone-users.csv";
    link.click();
    URL.revokeObjectURL(url);
  }

  return (
    <PageShell>
      <PageHeader
        title="Users"
        description="People who have talked to your agents, stitched across channels."
        actions={
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={exportCsv}
              disabled={!filtered.length}
            >
              <Download className="size-3.5" /> Export
            </Button>
            <Button variant="primary" size="sm" onClick={() => setDialogOpen(true)}>
              <Plus className="size-3.5" /> New user
            </Button>
          </>
        }
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Total users", value: users.length, detail: "identified callers" },
          { label: "New this week", value: newThisWeek, detail: "last 7 days" },
          { label: "With email", value: withEmail, detail: "contactable" },
          { label: "With phone", value: withPhone, detail: "verified numbers" },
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

      {error ? (
        <div className="mb-4 flex items-center justify-between gap-3 rounded-xl border border-danger/30 bg-danger-soft px-4 py-3 text-[11px] text-danger">
          <span className="flex items-center gap-2">
            <AlertTriangle className="size-3.5" /> {error}
          </span>
          <Button variant="secondary" size="xs" onClick={() => void refresh()}>
            Retry
          </Button>
        </div>
      ) : null}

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
                <th className="px-3 py-2.5 font-medium">Phone</th>
                <th className="px-3 py-2.5 font-medium">Tags</th>
                <th className="px-3 py-2.5 font-medium">First seen</th>
                <th className="px-3 py-2.5 font-medium">Last seen</th>
                <th className="w-10 px-3 py-2.5" />
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={6} className="px-4 py-10 text-center text-[11px] text-muted-foreground">
                    <Loader2 className="mx-auto mb-1 size-3.5 animate-spin" /> Loading users...
                  </td>
                </tr>
              ) : (
                filtered.map((user) => (
                  <tr
                    key={user.id}
                    onClick={() => setSelected(user)}
                    className="group cursor-pointer border-b border-border last:border-0 hover:bg-surface-subtle/50"
                  >
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-2.5">
                        <span className="grid size-8 shrink-0 place-items-center rounded-full bg-[linear-gradient(145deg,#f6f5f0,#e9e7df)] text-[10px] font-semibold text-muted-foreground">
                          {initials(user.name)}
                        </span>
                        <div className="min-w-0">
                          <div className="text-xs font-medium group-hover:underline">
                            {user.name}
                          </div>
                          <div className="truncate text-[10px] text-subtle-foreground">
                            {user.email || "No email"}
                          </div>
                        </div>
                      </div>
                    </td>
                    <td className="px-3 py-3 font-mono text-[11px] text-muted-foreground">
                      {user.phone || "—"}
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
                    <td className="px-3 py-3 text-[10px] text-subtle-foreground">
                      {formatDate(user.firstSeenAt)}
                    </td>
                    <td className="px-3 py-3 text-[10px] text-subtle-foreground">
                      {formatDate(user.lastSeenAt)}
                    </td>
                    <td className="px-3 py-3">
                      <button
                        type="button"
                        className="grid size-7 place-items-center rounded-md text-muted-foreground opacity-0 transition hover:bg-surface-strong group-hover:opacity-100"
                        aria-label={`Open ${user.name}`}
                        onClick={(event) => {
                          event.stopPropagation();
                          setSelected(user);
                        }}
                      >
                        <MoreHorizontal className="size-4" />
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
        {!loading && filtered.length === 0 ? (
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
                    {initials(selected.name)}
                  </span>
                  <div>
                    <SheetTitle className="text-sm font-semibold">{selected.name}</SheetTitle>
                    <SheetDescription className="flex items-center gap-1.5">
                      <Mail className="size-3" /> {selected.email || "No email"}
                    </SheetDescription>
                  </div>
                </div>
                <div className="mt-4 flex flex-wrap gap-1.5">
                  {selected.tags.map((tag) => (
                    <Badge key={tag} variant="outline">
                      {tag}
                    </Badge>
                  ))}
                </div>
              </div>
              <div className="flex-1 space-y-5 overflow-y-auto px-5 py-5">
                <div className="grid grid-cols-2 gap-2">
                  {[
                    { label: "First seen", value: formatDate(selected.firstSeenAt) },
                    { label: "Last seen", value: formatDate(selected.lastSeenAt) },
                  ].map((stat) => (
                    <div
                      key={stat.label}
                      className="rounded-lg border border-border bg-surface-subtle p-2.5"
                    >
                      <div className="text-[9px] uppercase tracking-wider text-subtle-foreground">
                        {stat.label}
                      </div>
                      <div className="mt-0.5 truncate text-[11px] font-semibold">{stat.value}</div>
                    </div>
                  ))}
                </div>

                <div className="space-y-2">
                  <h3 className="flex items-center gap-1.5 text-xs font-semibold">
                    <Phone className="size-3.5" /> Contact
                  </h3>
                  <div className="divide-y divide-border rounded-lg border border-border">
                    <div className="flex items-center justify-between gap-3 px-3 py-2">
                      <span className="text-[10px] text-muted-foreground">Email</span>
                      <span className="truncate text-[11px]">{selected.email || "—"}</span>
                    </div>
                    <div className="flex items-center justify-between gap-3 px-3 py-2">
                      <span className="text-[10px] text-muted-foreground">Phone</span>
                      <span className="font-mono text-[11px]">{selected.phone || "—"}</span>
                    </div>
                  </div>
                </div>

                <div>
                  <h3 className="mb-2 flex items-center gap-1.5 text-xs font-semibold">
                    <UserRound className="size-3.5" /> Metadata
                  </h3>
                  <pre className="max-h-52 overflow-auto rounded-lg border border-border bg-surface-subtle p-3 text-[10px] leading-relaxed text-muted-foreground">
                    {JSON.stringify(selected.metadata, null, 2)}
                  </pre>
                </div>

                <Button
                  variant="secondary"
                  size="sm"
                  className="w-full text-danger"
                  disabled={deletingId === selected.id}
                  onClick={() => void remove(selected)}
                >
                  {deletingId === selected.id ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <Trash2 className="size-3.5" />
                  )}
                  Delete user
                </Button>
              </div>
            </div>
          ) : null}
        </SheetContent>
      </Sheet>

      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>New user</DialogTitle>
            <DialogDescription>
              Create a contact record for a known caller.
            </DialogDescription>
          </DialogHeader>
          <DialogBody className="space-y-3">
            <Field label="Name" htmlFor={`${fieldIds}-name`}>
              <Input
                id={`${fieldIds}-name`}
                value={form.name}
                onChange={(event) => setForm((current) => ({ ...current, name: event.target.value }))}
                placeholder="Ada Lovelace"
              />
            </Field>
            <Field label="Email" htmlFor={`${fieldIds}-email`}>
              <Input
                id={`${fieldIds}-email`}
                type="email"
                value={form.email}
                onChange={(event) => setForm((current) => ({ ...current, email: event.target.value }))}
                placeholder="ada@example.com"
              />
            </Field>
            <Field label="Phone" htmlFor={`${fieldIds}-phone`}>
              <Input
                id={`${fieldIds}-phone`}
                value={form.phone}
                onChange={(event) => setForm((current) => ({ ...current, phone: event.target.value }))}
                placeholder="+15551234567"
              />
            </Field>
            <Field
              label="Tags"
              htmlFor={`${fieldIds}-tags`}
              description="Comma separated."
              renderControl={(controlProps) => (
                <Input
                  {...controlProps}
                  value={form.tags}
                  onChange={(event) => setForm((current) => ({ ...current, tags: event.target.value }))}
                  placeholder="vip, returning"
                />
              )}
            />
          </DialogBody>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setDialogOpen(false)}>
              Cancel
            </Button>
            <Button variant="primary" size="sm" onClick={() => void submit()} disabled={saving}>
              {saving ? <Loader2 className="size-3.5 animate-spin" /> : null}
              Create user
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}
