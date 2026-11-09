import type { Metadata, Viewport } from "next";
import { GeistSans } from "geist/font/sans";
import { GeistMono } from "geist/font/mono";
import { Toaster } from "sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { CommandMenuProvider } from "@/components/shell/command-menu";
import { AppProviders } from "@/components/providers";
import { defaultThemeSlug } from "@/astryx-themes";
import "@/lib/oneone-api-server";
import "./layers.css";
import "./globals.css";

export const metadata: Metadata = {
  title: "OneOne Labs · Voice Agents",
  description:
    "Build, test, and deploy production voice agents on an open-source Pipecat runtime.",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html
      lang="en"
      data-theme="light"
      data-astryx-theme={defaultThemeSlug}
      className={`${GeistSans.variable} ${GeistMono.variable}`}
    >
      <body className="min-h-dvh antialiased">
        <AppProviders>
          <CommandMenuProvider>
            <TooltipProvider delayDuration={250}>
              {children}
              <Toaster
                position="bottom-right"
                toastOptions={{
                  style: {
                    background: "var(--color-text-primary)",
                    color: "var(--color-background-surface)",
                    border: "1px solid var(--color-border)",
                    borderRadius: "var(--radius-element)",
                    fontSize: "var(--font-size-sm)",
                  },
                }}
              />
            </TooltipProvider>
          </CommandMenuProvider>
        </AppProviders>
      </body>
    </html>
  );
}
