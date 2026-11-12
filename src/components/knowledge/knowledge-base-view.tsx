"use client";

import * as React from "react";
import {
  Database,
  FileText,
  Globe2,
  Loader2,
  MoreHorizontal,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import type { KnowledgeDocument, KnowledgeIndexState } from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { DocumentStatusBadge, KnowledgeJobStatusBadge } from "@/components/common/status-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Field, Input, Textarea } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  createKnowledgeDocument,
  deleteKnowledgeDocument,
  listKnowledgeDocuments,
  listKnowledgeIndexes,
  reindexKnowledgeDocument,
  retryKnowledgeJob,
  searchKnowledge,
  uploadKnowledgeDocument,
  type KnowledgeSearchHit,
} from "@/lib/oneone-api";
import { cn } from "@/lib/utils";

const typeStyles: Record<string, string> = {
  PDF: "bg-[#fdf0ef] text-[#b23b34]",
  URL: "bg-[#eef3ff] text-[#2d5bb8]",
  CSV: "bg-[#eef7ef] text-[#237a43]",
  Markdown: "bg-[#f4eeff] text-[#6d3fc0]",
  Text: "bg-[#f5f4f0] text-[#5f5f59]",
  HTML: "bg-[#fdf6e9] text-[#8a6114]",
};

const documentTypes: KnowledgeDocument["type"][] = [
  "Text",
  "Markdown",
  "URL",
  "HTML",
  "CSV",
  "PDF",
];

function TypeIcon({ type }: { type: string }) {
  const Icon = type === "URL" ? Globe2 : FileText;
  return (
    <span className={cn("grid size-8 shrink-0 place-items-center rounded-lg", typeStyles[type])}>
      <Icon className="size-4" />
    </span>
  );
}

export function KnowledgeBaseView({
  agentId,
  items: initialItems = [],
}: {
  agentId?: string;
  items?: KnowledgeDocument[];
}) {
  const [items, setItems] = React.useState<KnowledgeDocument[]>(initialItems);
  const [indexState, setIndexState] = React.useState<KnowledgeIndexState | null>(null);
  const [loading, setLoading] = React.useState(initialItems.length === 0);
  const [error, setError] = React.useState<string | null>(null);
  const [query, setQuery] = React.useState("");
  const [addOpen, setAddOpen] = React.useState(false);
  const [retrievalQuery, setRetrievalQuery] = React.useState("");
  const [retrievalHits, setRetrievalHits] = React.useState<KnowledgeSearchHit[] | null>(null);
  const [searching, setSearching] = React.useState(false);
  const [busyId, setBusyId] = React.useState<string | null>(null);

  const refresh = React.useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true);
      try {
        const [documents, indexes] = await Promise.all([
          listKnowledgeDocuments(agentId),
          listKnowledgeIndexes(),
        ]);
        setItems(documents);
        setIndexState(indexes);
        setError(null);
      } catch (cause) {
        if (!silent) {
          setError(cause instanceof Error ? cause.message : "Could not load the knowledge base.");
        }
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [agentId]
  );

  React.useEffect(() => {
    void refresh();
  }, [refresh]);

  const activeJobs =
    items.filter(
      (item) => item.job?.status === "queued" || item.job?.status === "running"
    ).length + (indexState?.buildingJobId ? 1 : 0);

  React.useEffect(() => {
    if (activeJobs === 0) return;
    let stopped = false;
    let timer: number;
    async function poll() {
      await refresh(true);
      if (!stopped) timer = window.setTimeout(() => void poll(), 3000);
    }
    timer = window.setTimeout(() => void poll(), 3000);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [activeJobs, refresh]);

  const filtered = items.filter((item) =>
    `${item.name} ${item.type}`.toLowerCase().includes(query.toLowerCase())
  );
  const chunks = items.reduce((sum, item) => sum + item.chunks, 0);
  const tokens = items.reduce((sum, item) => sum + Number.parseFloat(item.tokens), 0);
  const activeIndexVersion =
    indexState?.versions.find((version) => version.active) ?? null;
  const indexLabel = !indexState
    ? "Unknown"
    : indexState.buildingJobId
      ? indexState.activeVersionStale && activeIndexVersion
        ? "Rebuilding"
        : "Building"
      : !activeIndexVersion
        ? "Draft"
        : indexState.activeVersionStale
          ? "Stale"
          : "Ready";
  const indexDetail = !indexState
    ? "Index status unavailable"
    : activeIndexVersion
      ? `${activeIndexVersion.provider} · ${activeIndexVersion.dimensions}d · ${activeIndexVersion.model}${
          activeIndexVersion.modelRevision
            ? `@${activeIndexVersion.modelRevision.slice(0, 8)}`
            : ""
        }`
      : indexState.buildingJobId
        ? "First index version in progress"
        : "No pinned index version";

  async function testRetrieval() {
    if (!retrievalQuery.trim()) return;
    setSearching(true);
    try {
      setRetrievalHits(await searchKnowledge(retrievalQuery.trim(), agentId, 5));
    } catch (cause) {
      toast.error("Could not search the knowledge base", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setSearching(false);
    }
  }

  async function reindex(document: KnowledgeDocument) {
    setBusyId(document.id);
    try {
      const submission = await reindexKnowledgeDocument(document.id);
      setItems((current) =>
        current.map((item) => (item.id === document.id ? submission.document : item))
      );
      toast.success(submission.job ? "Re-index queued" : "Source re-indexed");
    } catch (cause) {
      toast.error("Could not re-index the source", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function retry(document: KnowledgeDocument) {
    if (!document.job) return;
    setBusyId(document.id);
    try {
      const submission = await retryKnowledgeJob(document.job.id);
      setItems((current) =>
        current.map((item) => (item.id === document.id ? submission.document : item))
      );
      toast.success("Retry queued");
    } catch (cause) {
      toast.error("Could not retry indexing", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function remove(document: KnowledgeDocument) {
    if (!window.confirm(`Delete “${document.name}”? This cannot be undone.`)) return;
    setBusyId(document.id);
    try {
      await deleteKnowledgeDocument(document.id);
      setItems((current) => current.filter((item) => item.id !== document.id));
      toast.success("Source deleted");
    } catch (cause) {
      toast.error("Could not delete the source", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function addSource(input: {
    name: string;
    type: KnowledgeDocument["type"];
    content: string;
    file?: File | null;
  }) {
    try {
      const submission = input.file
        ? await uploadKnowledgeDocument(input.file, {
            name: input.name,
            agentIds: agentId ? [agentId] : [],
          })
        : await createKnowledgeDocument({
            name: input.name,
            type: input.type,
            content: input.content,
            agentIds: agentId ? [agentId] : [],
          });
      setItems((current) => [submission.document, ...current]);
      toast.success(submission.job ? "Source queued for indexing" : "Source indexed");
      setAddOpen(false);
    } catch (cause) {
      toast.error("Could not add the source", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    }
  }

  return (
    <PageShell>
      <PageHeader
        title="Knowledge Base"
        description="Ground your agent in policies, product docs, and URLs with retrieval-augmented generation."
        actions={
          <>
            <Button variant="secondary" size="sm" asChild>
              <a href="https://docs.pipecat.ai" target="_blank" rel="noreferrer">
                <Sparkles className="size-3.5" /> RAG guide
              </a>
            </Button>
            <Button variant="primary" size="sm" onClick={() => setAddOpen(true)}>
              <Plus className="size-3.5" /> Add source
            </Button>
          </>
        }
      />

      {error ? (
        <div className="mb-4 flex items-center justify-between gap-3 rounded-xl border border-danger/30 bg-danger-soft px-4 py-3 text-[11px] text-danger">
          <span>{error}</span>
          <Button variant="secondary" size="xs" onClick={() => void refresh()}>
            Retry
          </Button>
        </div>
      ) : null}

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-2 xl:grid-cols-5">
        {[
          { label: "Sources", value: items.length, detail: "PDF, URL, CSV, Markdown" },
          { label: "Indexed chunks", value: chunks, detail: "searchable segments" },
          {
            label: "Embedding tokens",
            value: `${tokens.toFixed(1)}k`,
            detail: "indexed text",
          },
          { label: "Active index", value: indexLabel, detail: indexDetail },
          { label: "Retrieval top-k", value: 3, detail: "citations per turn" },
        ].map((stat) => (
          <div key={stat.label} className="bg-surface px-4 py-3.5">
            <div className="text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
              {stat.label}
            </div>
            <div className="mt-1 truncate text-xl font-semibold tracking-[-0.03em]">
              {stat.value}
            </div>
            <div className="mt-0.5 truncate text-[10px] text-muted-foreground">{stat.detail}</div>
          </div>
        ))}
      </div>

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_340px]">
        <Card className="overflow-hidden">
          <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
            <div className="relative min-w-[200px] flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
              <Input
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search sources..."
                className="h-8 pl-8 text-xs"
              />
            </div>
            <span className="text-[10px] text-subtle-foreground">{filtered.length} sources</span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[700px] border-collapse text-left">
              <thead>
                <tr className="border-b border-border bg-surface-subtle/60 text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
                  <th className="px-4 py-2.5 font-medium">Source</th>
                  <th className="px-3 py-2.5 font-medium">Status</th>
                  <th className="px-3 py-2.5 font-medium">Chunks</th>
                  <th className="px-3 py-2.5 font-medium">Tokens</th>
                  <th className="px-3 py-2.5 font-medium">Updated</th>
                  <th className="w-10 px-3 py-2.5" />
                </tr>
              </thead>
              <tbody>
                {filtered.map((doc) => (
                  <tr
                    key={doc.id}
                    className="group border-b border-border last:border-0 hover:bg-surface-subtle/50"
                  >
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-2.5">
                        <TypeIcon type={doc.type} />
                        <div className="min-w-0">
                          <div className="max-w-[300px] truncate text-xs font-medium">
                            {doc.name}
                          </div>
                          <div className="mt-0.5 text-[10px] text-subtle-foreground">
                            {doc.type} · {doc.size}
                          </div>
                          {doc.job?.status === "failed" && doc.job.error ? (
                            <div className="mt-1 max-w-[320px] text-[10px] leading-snug text-danger">
                              {doc.job.error}
                            </div>
                          ) : null}
                        </div>
                      </div>
                    </td>
                    <td className="px-3 py-3">
                      <div className="flex flex-col items-start gap-1">
                        <DocumentStatusBadge status={doc.status} />
                        {doc.job && doc.job.status !== "completed" ? (
                          <KnowledgeJobStatusBadge status={doc.job.status} />
                        ) : null}
                      </div>
                    </td>
                    <td className="px-3 py-3 font-mono text-[11px] text-muted-foreground">
                      {doc.chunks}
                    </td>
                    <td className="px-3 py-3 font-mono text-[11px] text-muted-foreground">
                      {doc.tokens}
                    </td>
                    <td className="px-3 py-3 text-[11px] text-subtle-foreground">
                      {doc.updatedAt}
                    </td>
                    <td className="px-3 py-3">
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                          <button
                            type="button"
                            className="grid size-7 place-items-center rounded-md text-muted-foreground opacity-0 transition hover:bg-surface-strong hover:text-foreground group-hover:opacity-100"
                            aria-label="Source actions"
                          >
                            <MoreHorizontal className="size-4" />
                          </button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                          {doc.job?.status === "failed" && doc.job.retryable ? (
                            <>
                              <DropdownMenuItem
                                disabled={busyId === doc.id}
                                onSelect={() => void retry(doc)}
                              >
                                <RefreshCw className="size-3.5" /> Retry indexing
                              </DropdownMenuItem>
                              <DropdownMenuSeparator />
                            </>
                          ) : null}
                          <DropdownMenuItem
                            disabled={busyId === doc.id}
                            onSelect={() => void reindex(doc)}
                          >
                            <RefreshCw className="size-3.5" /> Re-index
                          </DropdownMenuItem>
                          <DropdownMenuSeparator />
                          <DropdownMenuItem
                            destructive
                            disabled={busyId === doc.id}
                            onSelect={() => void remove(doc)}
                          >
                            <Trash2 className="size-3.5" /> Delete
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {loading ? (
            <div className="flex items-center justify-center gap-2 px-4 py-14 text-[11px] text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin" /> Loading sources...
            </div>
          ) : null}
          {!loading && filtered.length === 0 ? (
            <div className="px-4 py-14 text-center">
              <Database className="mx-auto size-6 text-border-strong" />
              <p className="mt-2 text-xs font-medium">No sources match that search</p>
            </div>
          ) : null}
        </Card>

        <div className="space-y-5">
          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>Test retrieval</CardTitle>
                <CardDescription>See what the agent finds for a question.</CardDescription>
              </div>
            </CardHeader>
            <CardContent className="space-y-2.5">
              <Input
                value={retrievalQuery}
                onChange={(event) => setRetrievalQuery(event.target.value)}
                placeholder="What is the cancellation policy?"
                className="h-8 text-xs"
                onKeyDown={(event) => {
                  if (event.key === "Enter") void testRetrieval();
                }}
              />
              <Button
                variant="secondary"
                size="sm"
                className="w-full"
                onClick={() => void testRetrieval()}
                disabled={!retrievalQuery.trim() || searching}
              >
                {searching ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <Search className="size-3.5" />
                )}
                Search knowledge
              </Button>
              {retrievalHits && retrievalHits.length > 0 ? (
                <div className="space-y-2">
                  {retrievalHits.map((hit) => (
                    <div
                      key={hit.chunkId}
                      className="rounded-lg border border-border bg-surface-subtle p-3"
                    >
                      <div className="flex items-center gap-1.5 text-[9px] uppercase tracking-wider text-subtle-foreground">
                        <FileText className="size-3" /> Top result · {hit.score.toFixed(2)}
                      </div>
                      <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
                        {hit.text}
                      </p>
                      <div className="mt-2 flex flex-wrap gap-1">
                        <Badge variant="outline">{hit.documentName}</Badge>
                        <Badge variant="outline">chunk {hit.ordinal}</Badge>
                      </div>
                    </div>
                  ))}
                </div>
              ) : retrievalHits ? (
                <p className="rounded-lg border border-dashed border-border px-3 py-5 text-center text-[10px] text-subtle-foreground">
                  No matching chunks. Add a source or try different wording.
                </p>
              ) : (
                <p className="rounded-lg border border-dashed border-border px-3 py-5 text-center text-[10px] text-subtle-foreground">
                  Results will appear here
                </p>
              )}
            </CardContent>
          </Card>

          <div className="rounded-xl border border-border bg-[linear-gradient(135deg,#fcfbf7,#f7f4ff)] p-4">
            <div className="flex items-center gap-2 text-xs font-medium">
              <Sparkles className="size-3.5 text-[#6d4aff]" /> Local RAG, no lock-in
            </div>
            <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
              Sources are chunked and indexed by the OneOne knowledge service. Retrieval uses the
              configured embedding provider, or lexical search when no provider is set.
            </p>
            {activeIndexVersion ? (
              <p className="mt-2 break-all rounded-md bg-white/60 px-2 py-1 font-mono text-[9px] text-subtle-foreground">
                {activeIndexVersion.id} · {activeIndexVersion.chunkCount} chunks
              </p>
            ) : null}
            <Button variant="ghost" size="xs" className="mt-2 px-0" asChild>
              <a href="https://docs.pipecat.ai" target="_blank" rel="noreferrer">
                Read the RAG guide
              </a>
            </Button>
          </div>
        </div>
      </div>

      <AddSourceDialog open={addOpen} onOpenChange={setAddOpen} onSubmit={addSource} />
    </PageShell>
  );
}

function AddSourceDialog({
  open,
  onOpenChange,
  onSubmit,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSubmit: (input: {
    name: string;
    type: KnowledgeDocument["type"];
    content: string;
    file?: File | null;
  }) => Promise<void>;
}) {
  const [name, setName] = React.useState("");
  const [type, setType] = React.useState<KnowledgeDocument["type"]>("Text");
  const [content, setContent] = React.useState("");
  const [file, setFile] = React.useState<File | null>(null);
  const [saving, setSaving] = React.useState(false);

  React.useEffect(() => {
    if (!open) {
      setName("");
      setType("Text");
      setContent("");
      setFile(null);
      setSaving(false);
    }
  }, [open]);

  async function submit() {
    if (!file && (!name.trim() || !content.trim())) {
      toast.error("Add a name and content for the source.");
      return;
    }
    if (file && !name.trim()) {
      toast.error("Add a name for the uploaded source.");
      return;
    }
    setSaving(true);
    try {
      await onSubmit({
        name: name.trim(),
        type,
        content: content.trim(),
        file,
      });
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add a knowledge source</DialogTitle>
          <DialogDescription>
            Content is chunked, embedded when a provider is configured, and indexed for retrieval.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field label="Name">
            <Input
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Refund policy"
            />
          </Field>
          <Field
            label="Upload a file"
            description="PDF, Markdown, text, CSV, JSON, or HTML. The file type is detected automatically."
          >
            <Input
              type="file"
              accept=".pdf,.md,.markdown,.txt,.text,.log,.csv,.json,.html,.htm"
              onChange={(event) => {
                const selected = event.target.files?.[0] ?? null;
                setFile(selected);
                if (selected && !name.trim()) {
                  setName(selected.name.replace(/\.[^.]+$/, ""));
                }
              }}
            />
          </Field>
          {file ? null : (
            <>
              <Field label="Type">
                <Select
                  value={type}
                  onValueChange={(value) => setType(value as KnowledgeDocument["type"])}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {documentTypes.map((option) => (
                      <SelectItem key={option} value={option}>
                        {option}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
              <Field
                label="Content"
                description="Paste the text to index. For a URL source, paste a public URL to fetch or the page content."
              >
                <Textarea
                  value={content}
                  onChange={(event) => setContent(event.target.value)}
                  placeholder="Paste the content to index..."
                  className="min-h-32"
                />
              </Field>
            </>
          )}
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            onClick={() => void submit()}
            disabled={saving}
          >
            {saving ? <Loader2 className="size-3.5 animate-spin" /> : null}
            {file ? "Upload & index" : "Add source"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
