import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";
import type { AnalyticsStat } from "./types";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function formatDuration(seconds: number) {
  const minutes = Math.floor(seconds / 60);
  const remaining = seconds % 60;
  return `${minutes}m ${remaining.toString().padStart(2, "0")}s`;
}

export function formatCurrency(value: number) {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
  }).format(value);
}

export function formatAnalyticsValue(stat: AnalyticsStat) {
  switch (stat.kind) {
    case "currency":
      return formatCurrency(stat.value);
    case "seconds":
      return formatDuration(Math.round(stat.value));
    case "percent":
      return `${stat.value}%`;
    case "rating":
      return stat.value.toFixed(2);
    default:
      return stat.value.toLocaleString("en-US");
  }
}

export function formatAnalyticsDelta(stat: AnalyticsStat) {
  const prefix = stat.delta >= 0 ? "+" : "";
  if (stat.kind === "seconds") return `${prefix}${Math.round(stat.delta)}s`;
  if (stat.kind === "rating") return `${prefix}${stat.delta.toFixed(2)}`;
  if (stat.kind === "percent") return `${prefix}${stat.delta} pts`;
  return `${prefix}${stat.delta}%`;
}

export function initials(name: string) {
  return name
    .split(" ")
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase())
    .join("");
}
