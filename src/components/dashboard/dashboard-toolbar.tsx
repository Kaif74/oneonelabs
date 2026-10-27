"use client";

import * as React from "react";
import { Calendar, ChevronDown, LayoutGrid, Plus, Rows3 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

export function DashboardToolbar() {
  const [range, setRange] = React.useState("Last 7 days");
  const [agent, setAgent] = React.useState("All agents");
  const [stacked, setStacked] = React.useState(false);

  return (
    <div className="mb-4 flex flex-wrap items-center gap-2">
      <Button
        variant="secondary"
        size="sm"
        onClick={() => toast("View builder is part of the dashboards module")}
      >
        <Plus className="size-3.5" /> Create view
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="secondary" size="sm">
            <Calendar className="size-3.5" />
            {range}
            <span className="text-subtle-foreground">· UTC+5:30</span>
            <ChevronDown className="size-3 text-muted-foreground" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start">
          <DropdownMenuLabel>Date range</DropdownMenuLabel>
          {["Last 24 hours", "Last 7 days", "Last 30 days", "This quarter"].map((item) => (
            <DropdownMenuItem key={item} onSelect={() => setRange(item)}>
              {item}
            </DropdownMenuItem>
          ))}
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => toast("Custom date ranges land with dashboards")}>
            Custom range...
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <Button variant="secondary" size="sm">
        Granularity <span className="font-medium">Hourly</span>
        <ChevronDown className="size-3 text-muted-foreground" />
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="secondary" size="sm">
            {agent}
            <ChevronDown className="size-3 text-muted-foreground" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start">
          <DropdownMenuLabel>Filter by agent</DropdownMenuLabel>
          {["All agents", "Hotel Reservation Agent", "Lead Qualification Agent", "Support Triage Agent"].map(
            (item) => (
              <DropdownMenuItem key={item} onSelect={() => setAgent(item)}>
                {item}
              </DropdownMenuItem>
            )
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      <Button
        variant="ghost"
        size="sm"
        onClick={() => toast("Grouping options are mocked for now")}
      >
        <Plus className="size-3.5" /> Group by
      </Button>
      <Button
        variant={stacked ? "subtle" : "ghost"}
        size="sm"
        onClick={() => setStacked((value) => !value)}
      >
        {stacked ? <Rows3 className="size-3.5" /> : <LayoutGrid className="size-3.5" />}
        {stacked ? "Stacked view" : "Split view"}
      </Button>
    </div>
  );
}
