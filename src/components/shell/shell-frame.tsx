import type { ReactNode } from "react";

import { CommandMenuProvider } from "./command-menu";

export function ShellFrame({
  sidebar,
  topbar,
  children,
}: {
  sidebar: ReactNode;
  topbar: ReactNode;
  children: ReactNode;
}) {
  return (
    <CommandMenuProvider>
      <div className="app-shell">
        <a href="#app-main" className="app-skip-link">
          Skip to main content
        </a>
        {sidebar}
        <div className="app-shell-column">
          {topbar}
          <main id="app-main" tabIndex={-1} className="app-shell-main">
            {children}
          </main>
        </div>
      </div>
    </CommandMenuProvider>
  );
}
