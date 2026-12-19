import type { Campaign } from "./types";

export function getCampaignPlanningTimeZone(value: string | null): string | null {
  // The backend uses IANA zones for calling windows, not numeric UTC offsets.
  if (!value || /^[+-]/.test(value)) return null;
  try {
    new Intl.DateTimeFormat("en-US", { timeZone: value });
    return value;
  } catch {
    return null;
  }
}

export function tomorrowCampaignPlan(timeZone: string | null, now = new Date()): string | null {
  const zone = getCampaignPlanningTimeZone(timeZone);
  if (!zone || !Number.isFinite(now.getTime())) return null;

  // Compare wall-clock fields using UTC arithmetic, independent of the
  // browser's timezone. Resolve the offset on the target day (not today).
  const formatter = new Intl.DateTimeFormat("en-US", {
    timeZone: zone,
    calendar: "gregory",
    numberingSystem: "latn",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  function wallTime(date: Date): number {
    const parts = Object.fromEntries(
      formatter.formatToParts(date).map(({ type, value }) => [type, Number(value)])
    );
    return Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute);
  }

  const today = new Date(wallTime(now));
  const target = Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() + 1, 9);
  let candidate = target;
  for (let attempt = 0; attempt < 4; attempt += 1) {
    const instant = new Date(candidate);
    const difference = target - wallTime(instant);
    if (difference === 0) return instant.toISOString();
    candidate += difference;
  }
  // A skipped local date has no corresponding instant. Never invent one.
  return null;
}

export function createCampaignPlanLabel(workspaceTimeZone: string | null) {
  const timeZone = getCampaignPlanningTimeZone(workspaceTimeZone) ?? "UTC";
  const formatter = new Intl.DateTimeFormat("en-US", {
    timeZone,
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });

  return ({ status, startDate }: Pick<Campaign, "status" | "startDate">): string | null => {
    if (status === "draft") return "Manual launch required";
    // start_date may still be the plan after a manual launch, so it is not
    // evidence of when a running, paused, or completed campaign started.
    if (status !== "scheduled") return null;
    const date = startDate ? new Date(startDate) : null;
    if (!date || !Number.isFinite(date.getTime())) return "Manual launch required";
    return `Planned for ${formatter.format(date)} (${timeZone}) · manual launch required`;
  };
}
