"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ChevronDown,
  Clipboard,
  Copy,
  Download,
  MoreHorizontal,
  PhoneCall,
  Settings,
} from "lucide-react";
import { toast } from "sonner";
import { TopNav, TopNavHeading } from "@astryxdesign/core/TopNav";
import { Button } from "@astryxdesign/core/Button";
import { IconButton } from "@astryxdesign/core/IconButton";
import type { Agent } from "@/lib/types";
import type { AuthSession } from "@/lib/auth-types";
import { AgentAvatar } from "@/components/common/agent-avatar";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { UserMenu } from "./user-menu";
import { useAgentPreview } from "@/components/agents/agent-preview";
import { duplicateAgent, updateAgent } from "@/lib/oneone-api";

const statusLabel: Record<Agent["status"], string> = {
  active: "Live",
  draft: "Draft",
  paused: "Paused",
};

export function AgentTopbar({
  agent,
  session,
}: {
  agent: Agent;
  session: AuthSession;
  agents?: Agent[];
}) {
  const router = useRouter();
  const [busy, setBusy] = React.useState(false);
  const { openPreview } = useAgentPreview();

  function copyId() {
    void navigator.clipboard
      .writeText(agent.id)
      .then(() => toast.success("Agent ID copied", { description: agent.id }))
      .catch(() => toast.error("Could not copy the agent ID"));
  }

  function exportConfig() {
    const payload = {
      id: agent.id,
      name: agent.name,
      description: agent.description,
      status: agent.status,
      voice_id: agent.voiceId,
      voice_name: agent.voiceName,
      llm_provider: agent.llmProvider,
      llm_model: agent.llmModel,
      language: agent.language,
      temperature: agent.temperature,
      tags: agent.tags,
      first_message: agent.firstMessage,
      system_prompt: agent.systemPrompt,
    };
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" })
    );
    const link = document.createElement("a");
    link.href = url;
    link.download = `${agent.id}.json`;
    link.click();
    URL.revokeObjectURL(url);
    toast.success("Agent configuration exported");
  }

  async function duplicate() {
    setBusy(true);
    try {
      const copy = await duplicateAgent(agent.id);
      toast.success(`${copy.name} created`);
      router.push(`/agents/${copy.id}`);
      router.refresh();
    } catch (cause) {
      toast.error("Could not duplicate the agent", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusy(false);
    }
  }

  async function setStatus(status: Agent["status"], label: string) {
    setBusy(true);
    try {
      await updateAgent(agent.id, { status });
      toast.success(label);
      router.refresh();
    } catch (cause) {
      toast.error("Could not update the agent status", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusy(false);
    }
  }

  return (
    <TopNav
      label="Agent"
      heading={
        <TopNavHeading
          logo={
            <AgentAvatar
              initials={agent.initials}
              color={agent.color}
              size="sm"
              status={agent.status}
            />
          }
          heading={agent.name}
          subheading={statusLabel[agent.status]}
          headingHref={`/agents/${agent.id}`}
        />
      }
      endContent={
        <div className="flex shrink-0 items-center gap-1.5">
          <Button
            label="Preview"
            variant="secondary"
            size="sm"
            icon={<PhoneCall className="size-3.5" />}
            onClick={openPreview}
          />
          <Button
            label={agent.status === "active" ? "Published" : "Publish"}
            variant="primary"
            size="sm"
            isDisabled={busy || agent.status === "active"}
            isLoading={busy}
            onClick={() => void setStatus("active", "Agent published")}
          />
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <IconButton
                label="Publish options"
                variant="primary"
                size="sm"
                icon={<ChevronDown className="size-3.5" />}
              />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-56">
              <DropdownMenuLabel>Publish</DropdownMenuLabel>
              <DropdownMenuItem
                disabled={busy || agent.status === "active"}
                onSelect={() => void setStatus("active", "Agent published")}
              >
                Publish to production
              </DropdownMenuItem>
              <DropdownMenuItem
                disabled={busy || agent.status === "draft"}
                onSelect={() => void setStatus("draft", "Agent moved to draft")}
              >
                Save as draft
              </DropdownMenuItem>
              <DropdownMenuItem
                disabled={busy || agent.status === "paused"}
                onSelect={() => void setStatus("paused", "Agent paused")}
              >
                Pause agent
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem asChild>
                <Link href={`/agents/${agent.id}/versions`}>View version history</Link>
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <IconButton
                label="Agent actions"
                variant="ghost"
                size="sm"
                icon={<MoreHorizontal className="size-4" />}
              />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-56">
              <DropdownMenuLabel>Agent</DropdownMenuLabel>
              <DropdownMenuItem onSelect={copyId}>
                <Copy className="size-3.5" /> Copy agent ID
              </DropdownMenuItem>
              <DropdownMenuItem disabled={busy} onSelect={() => void duplicate()}>
                <Clipboard className="size-3.5" /> Duplicate agent
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={exportConfig}>
                <Download className="size-3.5" /> Export config
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem asChild>
                <Link href={`/agents/${agent.id}/settings`}>
                  <Settings className="size-3.5" /> Agent settings
                </Link>
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          <UserMenu session={session} />
        </div>
      }
    />
  );
}
