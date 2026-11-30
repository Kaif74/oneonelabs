"use client";

import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import type { AgentDirectoryEntry } from "@/lib/types";

const AgentDirectoryContext = createContext<AgentDirectoryEntry[]>([]);

export function AgentDirectoryProvider({ directory, children }: {
  directory: Promise<AgentDirectoryEntry[]>;
  children: ReactNode;
}) {
  const [entries, setEntries] = useState<AgentDirectoryEntry[]>([]);

  useEffect(() => {
    let active = true;
    void directory.then((value) => { if (active) setEntries(value); });
    return () => { active = false; };
  }, [directory]);

  return <AgentDirectoryContext.Provider value={entries}>{children}</AgentDirectoryContext.Provider>;
}

export function useAgentDirectory() {
  return useContext(AgentDirectoryContext);
}
