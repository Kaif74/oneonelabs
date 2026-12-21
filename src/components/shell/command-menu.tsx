"use client";

import * as React from "react";
import { usePathname, useRouter } from "next/navigation";
import {
  ArrowRight,
  AudioLines,
  BookOpen,
  Bot,
  Command,
  Home,
  MessageSquare,
  Phone,
  Plug,
  Plus,
  Search,
  Settings,
  Wrench,
} from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogTitle,
} from "@/components/ui/dialog";
import { AgentAvatar } from "@/components/common/agent-avatar";
import { protectedReturnTo } from "@/lib/auth-navigation";
import { workspaceUsersNavItem } from "@/lib/nav";
import { listAgents } from "@/lib/oneone-api";
import { cn } from "@/lib/utils";
import { toast } from "sonner";

interface CommandItem {
  id: string;
  label: string;
  group: string;
  href: string;
  icon: React.ReactNode;
  keywords?: string;
  shortcut?: string;
  workspaceOnly?: boolean;
}

const WorkspaceUsersIcon = workspaceUsersNavItem.icon;

const baseItems: CommandItem[] = [
  {
    id: "home",
    label: "Home",
    group: "Navigate",
    href: "/",
    icon: <Home className="size-3.5" />,
  },
  {
    id: "agents",
    label: "All agents",
    group: "Navigate",
    href: "/agents",
    icon: <Bot className="size-3.5" />,
  },
  {
    id: "conversations",
    label: "Conversations",
    group: "Navigate",
    href: "/conversations",
    icon: <MessageSquare className="size-3.5" />,
  },
  {
    id: "users",
    label: workspaceUsersNavItem.label,
    group: "Navigate",
    href: workspaceUsersNavItem.href,
    icon: <WorkspaceUsersIcon className="size-3.5" />,
    workspaceOnly: true,
  },
  {
    id: "knowledge",
    label: "Knowledge Base",
    group: "Configure",
    href: "/knowledge-base",
    icon: <BookOpen className="size-3.5" />,
  },
  {
    id: "tools",
    label: "Tools",
    group: "Configure",
    href: "/tools",
    icon: <Wrench className="size-3.5" />,
  },
  {
    id: "voices",
    label: "Voices",
    group: "Configure",
    href: "/voices",
    icon: <AudioLines className="size-3.5" />,
  },
  {
    id: "integrations",
    label: "Integrations",
    group: "Configure",
    href: "/integrations",
    icon: <Plug className="size-3.5" />,
  },
  {
    id: "phone",
    label: "Phone Numbers",
    group: "Deploy",
    href: "/phone-numbers",
    icon: <Phone className="size-3.5" />,
  },
  {
    id: "settings",
    label: "Workspace settings",
    group: "Navigate",
    href: "/settings",
    icon: <Settings className="size-3.5" />,
  },
];

const CommandContext = React.createContext<{
  open: boolean;
  setOpen: (open: boolean) => void;
}>({ open: false, setOpen: () => undefined });

export function useCommandMenu() {
  return React.useContext(CommandContext);
}

const commandViewportStyle: React.CSSProperties = {
  top: "calc(var(--command-viewport-offset, 0px) + 0.16 * var(--command-viewport-height, 100dvh))",
  maxHeight: "max(0px, calc(0.84 * var(--command-viewport-height, 100dvh) - 1rem))",
};

function observeCommandViewport(element: HTMLDivElement | null) {
  if (!element) return;
  const viewport = element.ownerDocument.defaultView?.visualViewport;
  if (!viewport) return;

  // On-screen keyboards and zoom can resize or pan only the visual viewport.
  function update() {
    if (!element || !viewport || viewport.height <= 0) return;
    element.style.setProperty("--command-viewport-offset", `${viewport.offsetTop}px`);
    element.style.setProperty("--command-viewport-height", `${viewport.height}px`);
  }

  update();
  viewport.addEventListener("resize", update);
  viewport.addEventListener("scroll", update);
  return () => {
    viewport.removeEventListener("resize", update);
    viewport.removeEventListener("scroll", update);
  };
}

export function CommandMenuProvider({ children }: { children: React.ReactNode }) {
  const [open, setOpen] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const [selected, setSelected] = React.useState(0);
  const [agents, setAgents] = React.useState<Awaited<ReturnType<typeof listAgents>>>([]);
  const router = useRouter();
  const onWorkspaceRoute = protectedReturnTo(usePathname()) !== null;

  React.useEffect(() => {
    let cancelled = false;
    if (open && agents.length === 0) {
      listAgents()
        .then((items) => {
          if (!cancelled) setAgents(items);
        })
        .catch((cause) => {
          if (!cancelled) {
            toast.error("Could not load agents", {
              description:
                cause instanceof Error ? cause.message : "Check the API connection.",
            });
          }
        });
    }
    return () => {
      cancelled = true;
    };
  }, [open, agents.length]);

  React.useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setOpen((current) => !current);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  React.useEffect(() => {
    if (!open) {
      setQuery("");
      setSelected(0);
    }
  }, [open]);

  const items = React.useMemo<CommandItem[]>(() => {
    return [
      ...baseItems.filter((item) => !item.workspaceOnly || onWorkspaceRoute),
      ...agents.map((agent) => ({
        id: `agent-${agent.id}`,
        label: agent.name,
        group: "Agents",
        href: `/agents/${agent.id}`,
        icon: <AgentAvatar initials={agent.initials} color={agent.color} size="xs" />,
        keywords: agent.description,
      })),
    ];
  }, [agents, onWorkspaceRoute]);

  const filtered = React.useMemo(() => {
    const normalized = query.trim().toLowerCase();
    if (!normalized) return items;
    return items.filter((item) =>
      `${item.label} ${item.group} ${item.keywords ?? ""}`
        .toLowerCase()
        .includes(normalized)
    );
  }, [query, items]);

  const groups = React.useMemo(() => {
    const map = new Map<string, CommandItem[]>();
    for (const item of filtered) {
      const list = map.get(item.group) ?? [];
      list.push(item);
      map.set(item.group, list);
    }
    return [...map.entries()];
  }, [filtered]);

  const choose = React.useCallback(
    (item: CommandItem) => {
      setOpen(false);
      router.push(item.href);
    },
    [router]
  );

  const onInputKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setSelected((current) => Math.min(current + 1, filtered.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setSelected((current) => Math.max(current - 1, 0));
    } else if (event.key === "Enter" && filtered[selected]) {
      event.preventDefault();
      choose(filtered[selected]);
    }
  };

  let runningIndex = -1;

  return (
    <CommandContext.Provider value={{ open, setOpen }}>
      {children}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent
          ref={observeCommandViewport}
          hideClose
          style={commandViewportStyle}
          className="top-[16%] flex max-w-[580px] translate-y-0 flex-col gap-0 overflow-hidden p-0"
        >
          <DialogTitle className="sr-only">Search and create</DialogTitle>
          <div className="flex shrink-0 items-center gap-2.5 border-b border-border px-4">
            <Search className="size-4 shrink-0 text-muted-foreground" />
            <input
              autoFocus
              value={query}
              onChange={(event) => {
                setQuery(event.target.value);
                setSelected(0);
              }}
              onKeyDown={onInputKeyDown}
              placeholder="Search agents, pages, and actions..."
              className="h-12 w-full bg-transparent text-[13px] outline-none placeholder:text-subtle-foreground"
            />
            <kbd className="rounded border border-border bg-surface-subtle px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
              ESC
            </kbd>
          </div>
          <div className="min-h-0 max-h-[380px] overflow-y-auto p-2">
            {groups.length === 0 ? (
              <div className="px-3 py-10 text-center text-xs text-muted-foreground">
                No results for “{query}”
              </div>
            ) : (
              groups.map(([group, groupItems]) => (
                <div key={group} className="mb-1 last:mb-0">
                  <div className="px-2 pb-1 pt-2 text-[10px] font-semibold uppercase tracking-wider text-subtle-foreground">
                    {group}
                  </div>
                  {groupItems.map((item) => {
                    runningIndex += 1;
                    const index = runningIndex;
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onMouseEnter={() => setSelected(index)}
                        onClick={() => choose(item)}
                        className={cn(
                          "flex w-full items-center gap-2.5 rounded-md px-2 py-2 text-left text-xs transition-colors",
                          index === selected
                            ? "bg-surface-strong text-foreground"
                            : "text-muted-foreground hover:bg-surface-subtle"
                        )}
                      >
                        <span className="grid size-6 shrink-0 place-items-center rounded-md border border-border bg-surface text-muted-foreground">
                          {item.icon}
                        </span>
                        <span className="flex-1 truncate font-medium text-foreground">
                          {item.label}
                        </span>
                        <ArrowRight className="size-3 text-subtle-foreground" />
                      </button>
                    );
                  })}
                </div>
              ))
            )}
          </div>
          <div className="flex shrink-0 items-center justify-between border-t border-border bg-surface-subtle px-4 py-2 text-[10px] text-muted-foreground">
            <span className="flex items-center gap-1.5">
              <Command className="size-3" />K to open anywhere
            </span>
            <span className="flex items-center gap-3">
              <span>↑↓ navigate</span>
              <span>↵ select</span>
            </span>
          </div>
        </DialogContent>
      </Dialog>
    </CommandContext.Provider>
  );
}

export function CommandMenuButton({
  variant = "sidebar",
}: {
  variant?: "sidebar" | "topbar";
}) {
  const { setOpen } = useCommandMenu();
  if (variant === "topbar") {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="flex h-8 w-full items-center gap-2 rounded-lg border border-border bg-surface px-2.5 text-xs text-muted-foreground transition hover:border-border-strong"
      >
        <Search className="size-3.5" />
        <span className="flex-1 text-left">Search & create</span>
        <span className="flex items-center gap-0.5 rounded border border-border bg-surface-subtle px-1 py-0.5 font-mono text-[9px]">
          <Command className="size-2.5" />K
        </span>
      </button>
    );
  }
  return (
    <button
      type="button"
      onClick={() => setOpen(true)}
      className="group flex h-8 w-full items-center gap-2 rounded-lg border border-border bg-surface px-2.5 text-xs text-muted-foreground shadow-[0_1px_1px_rgba(20,20,19,0.02)] transition hover:border-border-strong hover:text-foreground"
    >
      <Search className="size-3.5" />
      <span className="flex-1 text-left">Search & create</span>
      <span className="flex items-center gap-0.5 rounded border border-border bg-surface-subtle px-1 py-0.5 font-mono text-[9px] text-muted-foreground">
        <Command className="size-2.5" />K
      </span>
    </button>
  );
}

export function CommandHint({ label = "Create" }: { label?: string }) {
  const { setOpen } = useCommandMenu();
  return (
    <button
      type="button"
      onClick={() => setOpen(true)}
      className="flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground"
    >
      <Plus className="size-3" />
      {label}
    </button>
  );
}
