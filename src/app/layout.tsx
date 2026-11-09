import type { Metadata } from "next";
import { GeistSans } from "geist/font/sans";
import { GeistMono } from "geist/font/mono";
import { Toaster } from "sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { CommandMenuProvider } from "@/components/shell/command-menu";
import "@/lib/oneone-api-server";
import "./globals.css";

export const metadata: Metadata = {
  title: "OneOne Labs · Voice Agents",
  description:
    "Build, test, and deploy production voice agents on an open-source Pipecat runtime.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${GeistSans.variable} ${GeistMono.variable}`}>
      <body className="min-h-dvh antialiased">
        <CommandMenuProvider>
          <TooltipProvider delayDuration={250}>
            {children}
            <Toaster
              position="bottom-right"
              toastOptions={{
                style: {
                  background: "#141413",
                  color: "#fff",
                  border: "1px solid #2b2b29",
                  borderRadius: "10px",
                  fontSize: "12px",
                },
              }}
            />
          </TooltipProvider>
        </CommandMenuProvider>
      </body>
    </html>
  );
}
