"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { CardTitle } from "@/components/ui/card";

export function AnchoredCardTitle({ id, children }: { id: string; children: ReactNode }) {
  const titleRef = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    const fragment = `#${id}`;
    const title = titleRef.current;
    if (window.location.hash !== fragment || !title) return;

    let active = true;
    let frame: number | undefined;
    // The router can try the fragment before the chart mounts. Let the
    // rendered heading and its fonts settle before placing it below the header.
    void document.fonts.ready.then(() => {
      if (!active) return;
      frame = window.requestAnimationFrame(() => {
        if (window.location.hash !== fragment) return;
        title.scrollIntoView({ block: "start", behavior: "instant" });
        title.focus({ preventScroll: true });
      });
    });

    return () => {
      active = false;
      if (frame !== undefined) window.cancelAnimationFrame(frame);
    };
  }, [id]);

  return (
    <CardTitle ref={titleRef} id={id} tabIndex={-1} className="scroll-mt-20">
      {children}
    </CardTitle>
  );
}
