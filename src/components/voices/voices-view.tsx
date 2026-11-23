"use client";

import * as React from "react";
import Link from "next/link";
import {
  AlertTriangle,
  AudioLines,
  Loader2,
  Search,
  Settings2,
} from "lucide-react";
import type { Voice } from "@/lib/types";
import { listVoices } from "@/lib/oneone-api";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";

function voiceLanguage(voice: Voice): string {
  return voice.language || "Unknown";
}

export function VoicesView() {
  const [voices, setVoices] = React.useState<Voice[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [query, setQuery] = React.useState("");
  const [tab, setTab] = React.useState("all");

  const refresh = React.useCallback(async () => {
    setLoading(true);
    try {
      setVoices(await listVoices());
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load voices.");
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void refresh();
  }, [refresh]);

  const languages = Array.from(new Set(voices.map(voiceLanguage))).sort();
  const providers = Array.from(new Set(voices.map((voice) => voice.provider))).sort();

  const filtered = voices.filter((voice) => {
    const matchesTab =
      tab === "all" ||
      (tab === "english" && voiceLanguage(voice).toLowerCase().startsWith("en")) ||
      (tab === "multilingual" && !voiceLanguage(voice).toLowerCase().startsWith("en")) ||
      (tab === "female" && voice.gender.toLowerCase() === "female") ||
      (tab === "male" && voice.gender.toLowerCase() === "male");
    const matchesQuery = `${voice.name} ${voice.provider} ${voice.language} ${voice.id}`
      .toLowerCase()
      .includes(query.toLowerCase());
    return matchesTab && matchesQuery;
  });

  return (
    <PageShell>
      <PageHeader
        title="Voices"
        description="The speech synthesis catalog available to your agents."
        actions={
          <Button variant="secondary" size="sm" asChild>
            <Link href="/settings?section=providers">
              <Settings2 className="size-3.5" /> Provider settings
            </Link>
          </Button>
        }
      />

      <div className="mb-5 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {[
          { label: "Voices", value: voices.length, detail: "available in the catalog" },
          { label: "Providers", value: providers.length, detail: providers.join(", ") || "—" },
          { label: "Languages", value: languages.length, detail: languages.join(", ") || "—" },
          { label: "Gender split", value: `${voices.filter((voice) => voice.gender.toLowerCase() === "female").length}F / ${voices.filter((voice) => voice.gender.toLowerCase() === "male").length}M`, detail: "voice options" },
        ].map((stat) => (
          <div
            key={stat.label}
            className="rounded-xl border border-border bg-surface p-3.5"
          >
            <div className="text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
              {stat.label}
            </div>
            <div className="mt-1 text-xl font-semibold tracking-[-0.03em]">{stat.value}</div>
            <div className="mt-0.5 truncate text-[10px] text-muted-foreground">{stat.detail}</div>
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

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList>
            <TabsTrigger value="all">All voices</TabsTrigger>
            <TabsTrigger value="english">English</TabsTrigger>
            <TabsTrigger value="multilingual">Multilingual</TabsTrigger>
            <TabsTrigger value="female">Female</TabsTrigger>
            <TabsTrigger value="male">Male</TabsTrigger>
          </TabsList>
        </Tabs>
        <div className="relative ml-auto min-w-[200px] max-w-[280px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search voices..."
            className="h-8 pl-8 text-xs"
          />
        </div>
        <span className="text-[10px] text-subtle-foreground">{filtered.length} voices</span>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 py-10 text-[11px] text-muted-foreground">
          <Loader2 className="size-3.5 animate-spin" /> Loading voices...
        </div>
      ) : (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
          {filtered.map((voice) => (
            <Card
              key={voice.id}
              className="group overflow-hidden transition hover:border-border-strong"
            >
              <div className="relative flex items-start gap-3 p-4">
                <span className="grid size-10 shrink-0 place-items-center rounded-lg bg-[linear-gradient(145deg,#f6f5f0,#e9e7df)] text-[11px] font-semibold uppercase text-muted-foreground">
                  {voice.name.slice(0, 2).toUpperCase()}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <h3 className="truncate text-sm font-semibold tracking-[-0.01em]">
                      {voice.name}
                    </h3>
                  </div>
                  <div className="mt-0.5 text-[10px] text-muted-foreground">
                    {voice.provider}
                  </div>
                  <div className="mt-1 flex items-center gap-1.5">
                    <Badge variant="outline">{voice.language}</Badge>
                    <Badge variant="neutral">{voice.gender}</Badge>
                  </div>
                </div>
              </div>
              <p className="line-clamp-2 min-h-8 px-4 text-[11px] leading-relaxed text-muted-foreground">
                {voice.description || "No description"}
              </p>
              <div className="mt-4 flex items-center justify-between border-t border-border px-4 py-2.5">
                <span className="font-mono text-[10px] text-subtle-foreground">
                  {voice.id}
                </span>
                <span className="text-[10px] text-subtle-foreground">
                  Select in agent settings
                </span>
              </div>
            </Card>
          ))}
          {filtered.length === 0 ? (
            <div className="col-span-full rounded-xl border border-dashed border-border-strong px-6 py-14 text-center">
              <AudioLines className="mx-auto size-5 text-border-strong" />
              <p className="mt-2 text-xs font-medium">
                {voices.length === 0 ? "No voices configured" : "No voices match"}
              </p>
              <p className="mt-1 text-[11px] text-muted-foreground">
                {voices.length === 0
                  ? "Connect a Deepgram speech provider in Settings → Provider connections to load its voices."
                  : "Try a different search or filter."}
              </p>
            </div>
          ) : null}
        </div>
      )}

      <div className="mt-6 grid gap-5 lg:grid-cols-[minmax(0,1fr)_360px]">
        <Card>
          <CardHeader>
            <div>
              <CardTitle>How voices work</CardTitle>
              <CardDescription>
                Voices come from the server-side catalog. Agents reference a voice by id.
              </CardDescription>
            </div>
            <Badge variant="success" dot>
              Catalog live
            </Badge>
          </CardHeader>
          <CardContent className="divide-y divide-border">
            {providers.length === 0 ? (
              <p className="py-4 text-[11px] text-muted-foreground">
                No providers are configured.
              </p>
            ) : (
              providers.map((provider) => (
                <div key={provider} className="flex items-center gap-3 py-3 first:pt-0 last:pb-0">
                  <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-surface-strong text-muted-foreground">
                    <AudioLines className="size-4" />
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-medium">{provider}</div>
                    <div className="text-[10px] text-muted-foreground">
                      {voices.filter((voice) => voice.provider === provider).length} voices
                    </div>
                  </div>
                  <Badge variant="success">Ready</Badge>
                </div>
              ))
            )}
          </CardContent>
        </Card>

        <div className="rounded-xl border border-border bg-[linear-gradient(145deg,#fcfbf7,#f4f1ff)] p-5">
          <span className="grid size-9 place-items-center rounded-lg bg-surface shadow-sm">
            <AudioLines className="size-4 text-[#6d4aff]" />
          </span>
          <h3 className="mt-3 text-sm font-semibold tracking-[-0.01em]">Bring your own voice</h3>
          <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
            The catalog is managed by the platform operator. To add a hosted or cloned voice,
            configure the provider on the backend and restart the service.
          </p>
        </div>
      </div>
    </PageShell>
  );
}
