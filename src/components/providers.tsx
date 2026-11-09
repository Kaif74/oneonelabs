"use client";

import Link from "next/link";
import { Theme } from "@astryxdesign/core/theme";
import { LinkProvider } from "@astryxdesign/core/Link";
import { defaultThemeSlug, themes } from "@/astryx-themes";

/**
 * App-wide Astryx providers.
 *
 * The root Theme mirrors its theme attribute onto <html>, so the layout sets
 * the same attribute during SSR to avoid a flash of unstyled tokens. Mode is
 * pinned to light because the remaining legacy screens still use fixed light
 * surfaces; dark mode can be enabled once every surface is tokenized.
 */
export function AppProviders({ children }: { children: React.ReactNode }) {
  return (
    <Theme theme={themes[defaultThemeSlug]} mode="light">
      <LinkProvider component={Link}>{children}</LinkProvider>
    </Theme>
  );
}
