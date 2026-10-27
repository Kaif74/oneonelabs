"use client";

import * as React from "react";
import { Download } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

export function AnalysisToolbar() {
  return (
    <div className="flex items-center gap-2">
      <Select defaultValue="7d">
        <SelectTrigger className="h-8 w-auto min-w-[120px] text-xs">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="24h">Last 24 hours</SelectItem>
          <SelectItem value="7d">Last 7 days</SelectItem>
          <SelectItem value="30d">Last 30 days</SelectItem>
          <SelectItem value="qtr">This quarter</SelectItem>
        </SelectContent>
      </Select>
      <Button
        variant="secondary"
        size="sm"
        onClick={() => toast.success("Analysis report exported (mock)")}
      >
        <Download className="size-3.5" /> Export
      </Button>
    </div>
  );
}
