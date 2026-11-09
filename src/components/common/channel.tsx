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
  Web: { icon: Globe2, className: "bg-blue-subtle text-blue-vivid" },
  Phone: { icon: Phone, className: "bg-green-subtle text-green-vivid" },
  WhatsApp: { icon: MessageCircle, className: "bg-green-subtle text-green-vivid" },
  SMS: { icon: MessageSquare, className: "bg-orange-subtle text-orange-vivid" },
  Slack: { icon: Hash, className: "bg-purple-subtle text-purple-vivid" },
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
