"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { ArrowRight, Search, X } from "lucide-react";
import { toast } from "sonner";
import { AgentAvatar } from "@/components/common/agent-avatar";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { workspaceNavWithAgents } from "@/lib/nav";
import { listAgents } from "@/lib/oneone-api";
import { cn } from "@/lib/utils";

interface CommandItem {
  id: string;
  label: string;
  group: string;
  href: string;
  icon: React.ReactNode;
  keywords?: string;
}

const baseItems: CommandItem[] = workspaceNavWithAgents([]).flatMap(({ label, items }) =>
  items.map((item) => ({
    id: item.href,
    label: item.label,
    group: label,
    href: item.href,
    icon: <item.icon aria-hidden="true" className="size-4" />,
    keywords: item.href === "/" ? "Home" : item.href === "/outbound" ? "Outbound" : undefined,
  }))
);

const CommandContext = React.createContext<{
  open: boolean;
  setOpen: (open: boolean, focusReturn?: HTMLElement | null) => void;
}>({ open: false, setOpen: () => undefined });

export function useCommandMenu() {
  return React.useContext(CommandContext);
}

export function CommandMenuProvider({ children }: { children: React.ReactNode }) {
  const [open, updateOpen] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const [selected, setSelected] = React.useState(0);
  const [agents, setAgents] = React.useState<Awaited<ReturnType<typeof listAgents>> | null>(null);
  const opener = React.useRef<HTMLElement | null>(null);
  const input = React.useRef<HTMLInputElement>(null);
  const resultListId = React.useId();
  const router = useRouter();

  const setOpen = React.useCallback((next: boolean, focusReturn?: HTMLElement | null) => {
    if (next) {
      opener.current = focusReturn ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null);
      setAgents(null);
    } else {
      setQuery("");
      setSelected(0);
    }
    updateOpen(next);
  }, []);

  React.useEffect(() => {
    if (!open) return;
    let cancelled = false;
    void listAgents().then(
      (items) => { if (!cancelled) setAgents(items); },
      (cause) => {
        if (!cancelled) {
          setAgents([]);
          toast.error("Could not load agents", {
            description: cause instanceof Error ? cause.message : "Check the API connection.",
          });
        }
      }
    );
    return () => {
      cancelled = true;
    };
  }, [open]);

  React.useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.repeat || event.altKey || event.shiftKey) return;
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        if (!open && document.querySelector('[role="dialog"][data-state="open"], dialog[open]')) return;
        event.preventDefault();
        setOpen(!open);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, setOpen]);

  const items = React.useMemo<CommandItem[]>(() => [
    ...baseItems,
    ...(agents ?? []).map((agent) => ({
      id: "agent-" + agent.id,
      label: agent.name,
      group: "Agents",
      href: "/agents/" + encodeURIComponent(agent.id),
      icon: <AgentAvatar initials={agent.initials} color={agent.color} size="xs" />,
      keywords: agent.description,
    })),
  ], [agents]);

  const normalized = query.trim().toLowerCase();
  const filtered = items.filter((item) =>
    (item.label + " " + item.group + " " + (item.keywords ?? "")).toLowerCase().includes(normalized)
  );
  const groups = new Map<string, { item: CommandItem; index: number }[]>();
  filtered.forEach((item, index) => groups.set(item.group, [...(groups.get(item.group) ?? []), { item, index }]));
  const activeIndex = Math.min(selected, filtered.length - 1);
  const optionId = (index: number) => resultListId + "-option-" + index;

  const choose = (item: CommandItem) => {
    setOpen(false);
    router.push(item.href);
  };

  function handleKeys(event: React.KeyboardEvent<HTMLInputElement>) {
    if (event.nativeEvent.isComposing || !filtered.length) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const direction = event.key === "ArrowDown" ? 1 : -1;
      const next = Math.max(0, Math.min(activeIndex + direction, filtered.length - 1));
      setSelected(next);
      document.getElementById(optionId(next))?.scrollIntoView({ block: "nearest" });
    } else if (event.key === "Enter" && filtered[activeIndex]) {
      event.preventDefault();
      choose(filtered[activeIndex]);
    }
  }

  return (
    <CommandContext.Provider value={{ open, setOpen }}>
      {children}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent
          hideClose
          className="app-command-dialog overflow-hidden"
          onOpenAutoFocus={(event) => {
            event.preventDefault();
            input.current?.focus();
          }}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            const trigger = opener.current;
            const opts = { preventScroll: true };
            if (trigger?.isConnected && trigger !== document.body && trigger.getClientRects().length) {
              trigger.focus(opts);
              if (document.activeElement === trigger) return;
            }
            document.getElementById("app-main")?.focus(opts);
          }}
        >
          <DialogTitle className="sr-only">Search workspace</DialogTitle>
          <DialogDescription className="sr-only">
            Type to find a page or agent. Use the arrow keys and Enter to open a result.
          </DialogDescription>
          <div className="flex items-center gap-2.5 border-b border-border px-3">
            <Search aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
            <input
              ref={input}
              value={query}
              onChange={(event) => {
                setQuery(event.target.value);
                setSelected(0);
              }}
              onKeyDown={handleKeys}
              placeholder="Find a page or agent"
              className="min-h-12 min-w-0 flex-1 rounded-md bg-transparent text-sm placeholder:text-subtle-foreground"
              role="combobox"
              aria-label="Search pages and agents"
              aria-autocomplete="list"
              aria-expanded={open}
              aria-controls={resultListId}
              aria-activedescendant={activeIndex >= 0 ? optionId(activeIndex) : undefined}
              autoComplete="off"
            />
            <DialogClose className="app-shell-icon" aria-label="Close search">
              <X aria-hidden="true" className="size-4" />
            </DialogClose>
          </div>
          <p role="status" className={filtered.length ? "sr-only" : "p-5 text-sm text-muted-foreground"}>
            {filtered.length ? filtered.length + " results" : "No results for “" + query + "”"}
          </p>
          <div id={resultListId} role="listbox" aria-label="Search results" className="max-h-[min(58dvh,24rem)] overflow-y-auto p-2">
            {[...groups].map(([group, groupItems]) => (
              <div key={group} role="group" aria-label={group} className="mb-1 last:mb-0">
                <div aria-hidden="true" className="px-2 py-1.5 text-[11px] font-semibold uppercase tracking-wider text-subtle-foreground">
                  {group}
                </div>
                {groupItems.map(({ item, index }) => (
                  <div
                    key={item.id}
                    id={optionId(index)}
                    role="option"
                    aria-selected={index === activeIndex}
                    onMouseMove={() => setSelected(index)}
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => choose(item)}
                    className={cn(
                      "flex min-h-10 cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-2 text-start text-sm",
                      index === activeIndex && "bg-surface-strong font-semibold"
                    )}
                  >
                    <span aria-hidden="true" className="grid size-6 shrink-0 place-items-center text-muted-foreground">
                      {item.icon}
                    </span>
                    <span className="min-w-0 flex-1 truncate">{item.label}</span>
                    <ArrowRight aria-hidden="true" className="size-3.5 text-muted-foreground" />
                  </div>
                ))}
              </div>
            ))}
          </div>
          <div className="border-t border-border bg-surface-subtle px-4 py-2 text-xs text-muted-foreground">
            Arrow keys to move · Enter to open · Esc to close
          </div>
        </DialogContent>
      </Dialog>
    </CommandContext.Provider>
  );
}

export function CommandMenuButton({
  variant = "sidebar",
  onOpen,
}: {
  variant?: "sidebar" | "topbar";
  onOpen?: () => void;
}) {
  const { setOpen } = useCommandMenu();
  return (
    <button
      type="button"
      onClick={(event) => {
        if (onOpen) onOpen();
        else setOpen(true, event.currentTarget);
      }}
      className={cn(
        "flex items-center justify-center gap-2 rounded-lg border border-border bg-surface px-2.5 text-sm font-medium text-foreground hover:bg-surface-subtle",
        variant === "sidebar" ? "min-h-10 w-full" : "min-h-10"
      )}
      aria-label="Open workspace search"
      aria-keyshortcuts="Control+k Meta+k"
      aria-haspopup="dialog"
    >
      <Search aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
      <span className={variant === "sidebar" ? "min-w-0 flex-1 truncate text-start" : "hidden sm:inline"}>
        {variant === "sidebar" ? "Find a page or agent" : "Search"}
      </span>
      {variant === "topbar" ? (
        <kbd aria-hidden="true" className="hidden whitespace-nowrap rounded border border-border bg-surface-subtle px-1 font-mono text-[10px] text-muted-foreground sm:inline">
          ⌘ / Ctrl K
        </kbd>
      ) : null}
    </button>
  );
}
