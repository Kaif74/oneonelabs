import {
  Globe2,
  Hash,
  MessageCircle,
  MessageSquare,
  Phone,
  type LucideIcon,
} from "lucide-react";
import type { Channel } from "@/lib/types";
import { cn } from "@/lib/utils";

const map: Record<Channel, { icon: LucideIcon; className: string }> = {
  Web: { icon: Globe2, className: "bg-[#eef3ff] text-[#2d5bb8]" },
  Phone: { icon: Phone, className: "bg-[#eef7ef] text-[#237a43]" },
  WhatsApp: { icon: MessageCircle, className: "bg-[#e8f8ee] text-[#1a7f45]" },
  SMS: { icon: MessageSquare, className: "bg-[#f9f1e6] text-[#9a5b17]" },
  Slack: { icon: Hash, className: "bg-[#f5eeff] text-[#6b3aa8]" },
};

export function ChannelIcon({
  channel,
  className,
}: {
  channel: Channel;
  className?: string;
}) {
  const item = map[channel];
  const Icon = item.icon;
  return (
    <span
      className={cn(
        "grid size-7 shrink-0 place-items-center rounded-md",
        item.className,
        className
      )}
      title={channel}
    >
      <Icon className="size-3.5" />
    </span>
  );
}

export function ChannelBadge({ channel }: { channel: Channel }) {
  const item = map[channel];
  const Icon = item.icon;
  return (
    <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
      <span className={cn("grid size-5 place-items-center rounded", item.className)}>
        <Icon className="size-3" />
      </span>
      {channel}
    </span>
  );
}
