import Link from "next/link";
import { Compass } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";

export default function NotFound() {
  return (
    <div className="grid min-h-dvh place-items-center bg-background px-4 py-10">
      <Card className="w-full max-w-md">
        <CardContent className="flex flex-col items-center gap-3 p-8 text-center">
          <span className="grid size-11 place-items-center rounded-full bg-surface-strong text-muted-foreground">
            <Compass className="size-5" />
          </span>
          <h1 className="text-lg font-semibold tracking-[-0.01em]">Page not found</h1>
          <p className="max-w-sm text-sm leading-relaxed text-muted-foreground">
            The page you asked for does not exist, or you no longer have access to it.
          </p>
          <Button variant="primary" size="sm" className="mt-1" asChild>
            <Link href="/">Back to workspace</Link>
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}
