"use client";

import * as React from "react";
import {
  Database,
  Download,
  FileText,
  Globe2,
  Link2,
  MoreHorizontal,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  UploadCloud,
} from "lucide-react";
import { toast } from "sonner";
import type { KnowledgeDocument } from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { DocumentStatusBadge } from "@/components/common/status-badge";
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
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { knowledgeDocuments } from "@/lib/mock-data";
import { cn } from "@/lib/utils";

const typeStyles: Record<string, string> = {
  PDF: "bg-[#fdf0ef] text-[#b23b34]",
  URL: "bg-[#eef3ff] text-[#2d5bb8]",
  CSV: "bg-[#eef7ef] text-[#237a43]",
  Markdown: "bg-[#f4eeff] text-[#6d3fc0]",
  Text: "bg-[#f5f4f0] text-[#5f5f59]",
  HTML: "bg-[#fdf6e9] text-[#8a6114]",
};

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
  items = knowledgeDocuments,
}: {
  agentId?: string;
  items?: KnowledgeDocument[];
}) {
  const [query, setQuery] = React.useState("");
  const [addOpen, setAddOpen] = React.useState(false);
  const [retrievalQuery, setRetrievalQuery] = React.useState("");
  const [retrievalResult, setRetrievalResult] = React.useState<string | null>(null);

  const filtered = items.filter((item) =>
    `${item.name} ${item.type}`.toLowerCase().includes(query.toLowerCase())
  );
  const chunks = items.reduce((sum, item) => sum + item.chunks, 0);
  const tokens = items.reduce((sum, item) => sum + Number.parseFloat(item.tokens), 0);

  function testRetrieval() {
    if (!retrievalQuery.trim()) return;
    setRetrievalResult(
      "Guests may cancel free of charge up to 48 hours before check-in. Cancellations inside 48 hours are charged one night plus tax. (Hotel Policies.pdf · chunk 12)"
    );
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

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Sources", value: items.length, detail: "PDF, URL, CSV, Markdown" },
          { label: "Indexed chunks", value: chunks, detail: "searchable segments" },
          {
            label: "Embedding tokens",
            value: `${tokens.toFixed(1)}k`,
            detail: "BAAI/bge-m3 · 1024d",
          },
          { label: "Retrieval top-k", value: 6, detail: "per agent turn" },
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
            <Select defaultValue="all">
              <SelectTrigger className="h-8 w-auto min-w-[130px] text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All sources</SelectItem>
                <SelectItem value="indexed">Indexed</SelectItem>
                <SelectItem value="processing">Processing</SelectItem>
                <SelectItem value="failed">Failed</SelectItem>
              </SelectContent>
            </Select>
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
                        </div>
                      </div>
                    </td>
                    <td className="px-3 py-3">
                      <DocumentStatusBadge status={doc.status} />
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
                          <DropdownMenuItem
                            onSelect={() => toast.success("Re-indexing source (mock)")}
                          >
                            <RefreshCw className="size-3.5" /> Re-index
                          </DropdownMenuItem>
                          <DropdownMenuItem
                            onSelect={() => toast.success("Download started (mock)")}
                          >
                            <Download className="size-3.5" /> Download
                          </DropdownMenuItem>
                          <DropdownMenuSeparator />
                          <DropdownMenuItem
                            destructive
                            onSelect={() => toast("Delete is disabled in the prototype")}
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
          {filtered.length === 0 ? (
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
                  if (event.key === "Enter") testRetrieval();
                }}
              />
              <Button
                variant="secondary"
                size="sm"
                className="w-full"
                onClick={testRetrieval}
                disabled={!retrievalQuery.trim()}
              >
                <Search className="size-3.5" /> Search knowledge
              </Button>
              {retrievalResult ? (
                <div className="rounded-lg border border-border bg-surface-subtle p-3">
                  <div className="flex items-center gap-1.5 text-[9px] uppercase tracking-wider text-subtle-foreground">
                    <FileText className="size-3" /> Top result · 0.89
                  </div>
                  <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
                    {retrievalResult}
                  </p>
                  <div className="mt-2 flex gap-1">
                    <Badge variant="outline">Hotel Policies.pdf</Badge>
                    <Badge variant="outline">chunk 12</Badge>
                  </div>
                </div>
              ) : (
                <p className="rounded-lg border border-dashed border-border px-3 py-5 text-center text-[10px] text-subtle-foreground">
                  Results will appear here
                </p>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>Retrieval settings</CardTitle>
                <CardDescription>Applied to every agent turn.</CardDescription>
              </div>
            </CardHeader>
            <CardContent className="space-y-3">
              <Field label="Embedding model">
                <Select defaultValue="bge-m3">
                  <SelectTrigger className="h-8 text-xs">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="bge-m3">BAAI/bge-m3 · local</SelectItem>
                    <SelectItem value="nomic">Nomic Embed v2 · local</SelectItem>
                    <SelectItem value="openai">OpenAI text-embedding-3 · BYOK</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <div className="grid grid-cols-2 gap-3">
                <Field label="Chunk size">
                  <Input defaultValue="800" className="h-8 text-xs" />
                </Field>
                <Field label="Overlap">
                  <Input defaultValue="120" className="h-8 text-xs" />
                </Field>
              </div>
              <Field label="Top-k results">
                <Input defaultValue="6" className="h-8 text-xs" />
              </Field>
              <div className="flex items-center justify-between border-t border-border pt-3">
                <div>
                  <div className="text-[11px] font-medium">Reranking</div>
                  <div className="text-[10px] text-muted-foreground">Cross-encoder rerank</div>
                </div>
                <Switch defaultChecked />
              </div>
              <Button
                variant="secondary"
                size="sm"
                className="w-full"
                onClick={() => toast.success("Retrieval settings saved")}
              >
                Save settings
              </Button>
            </CardContent>
          </Card>

          <div className="rounded-xl border border-border bg-[linear-gradient(135deg,#fcfbf7,#f7f4ff)] p-4">
            <div className="flex items-center gap-2 text-xs font-medium">
              <Sparkles className="size-3.5 text-[#6d4aff]" /> Local RAG, no lock-in
            </div>
            <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
              Embeddings and reranking run locally by default. Point them at a hosted provider
              with your own key when you need more throughput.
            </p>
            <Button variant="ghost" size="xs" className="mt-2 px-0" asChild>
              <a href="https://docs.pipecat.ai" target="_blank" rel="noreferrer">
                Read the RAG guide
              </a>
            </Button>
          </div>
        </div>
      </div>

      <AddSourceDialog open={addOpen} onOpenChange={setAddOpen} />
    </PageShell>
  );
}

function AddSourceDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [url, setUrl] = React.useState("");
  const [text, setText] = React.useState("");

  function add() {
    onOpenChange(false);
    setUrl("");
    setText("");
    toast.success("Source queued for indexing", {
      description: "Mock ingestion · the FastAPI RAG worker will process it next.",
    });
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add a knowledge source</DialogTitle>
          <DialogDescription>
            URLs, files, and raw text are chunked, embedded, and indexed for retrieval.
          </DialogDescription>
        </DialogHeader>
        <DialogBody>
          <Tabs defaultValue="url">
            <TabsList className="w-full">
              <TabsTrigger value="url" className="flex-1">
                <Link2 className="mr-1.5 size-3" /> URL
              </TabsTrigger>
              <TabsTrigger value="file" className="flex-1">
                <UploadCloud className="mr-1.5 size-3" /> File
              </TabsTrigger>
              <TabsTrigger value="text" className="flex-1">
                <FileText className="mr-1.5 size-3" /> Text
              </TabsTrigger>
            </TabsList>
            <TabsContent value="url" className="mt-4 space-y-3">
              <Field label="Website URL" hint="We crawl linked pages one level deep">
                <Input
                  value={url}
                  onChange={(event) => setUrl(event.target.value)}
                  placeholder="https://example.com/help"
                />
              </Field>
              <Field label="Or sync a sitemap">
                <Input placeholder="https://example.com/sitemap.xml" />
              </Field>
            </TabsContent>
            <TabsContent value="file" className="mt-4">
              <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-border-strong bg-surface-subtle/50 px-6 py-10 text-center">
                <span className="grid size-10 place-items-center rounded-full border border-border bg-surface">
                  <UploadCloud className="size-4 text-muted-foreground" />
                </span>
                <p className="mt-2 text-xs font-medium">Drop files here or browse</p>
                <p className="mt-1 text-[10px] text-subtle-foreground">
                  PDF, DOCX, CSV, TXT, Markdown, HTML · up to 50 MB
                </p>
                <Button variant="secondary" size="sm" className="mt-3">
                  Browse files
                </Button>
              </div>
            </TabsContent>
            <TabsContent value="text" className="mt-4 space-y-3">
              <Field label="Title">
                <Input placeholder="Refund policy" />
              </Field>
              <Field label="Content">
                <Textarea
                  value={text}
                  onChange={(event) => setText(event.target.value)}
                  placeholder="Paste the content to index..."
                  className="min-h-32"
                />
              </Field>
            </TabsContent>
          </Tabs>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button variant="primary" size="sm" onClick={add}>
            Add source
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
