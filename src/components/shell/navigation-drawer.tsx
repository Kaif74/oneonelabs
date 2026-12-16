"use client";

import { Menu, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet";
import { useCommandMenu } from "./command-menu";

export function NavigationDrawer({
  label,
  children,
}: {
  label: string;
  children: (onNavigate: () => void, onOpenSearch: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const closeButton = useRef<HTMLButtonElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const handoffToSearch = useRef(false);
  const { setOpen: setCommandOpen } = useCommandMenu();

  useEffect(() => {
    const desktop = matchMedia("(min-width: 64rem)");
    const onSizeChange = () => {
      if (desktop.matches) setOpen(false);
    };
    desktop.addEventListener("change", onSizeChange);
    return () => desktop.removeEventListener("change", onSizeChange);
  }, []);

  return (
    <Sheet open={open} onOpenChange={setOpen}>
      <SheetTrigger asChild>
        <button ref={trigger} type="button" className="app-shell-icon app-nav-trigger" aria-label={"Open " + label.toLowerCase()}>
          <Menu aria-hidden="true" className="size-5" />
        </button>
      </SheetTrigger>
      <SheetContent
        side="left"
        hideClose
        className="app-navigation-drawer max-w-[min(20rem,calc(100vw-1.5rem))] p-0"
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          closeButton.current?.focus();
        }}
        onCloseAutoFocus={(event) => {
          if (handoffToSearch.current) {
            handoffToSearch.current = false;
            event.preventDefault();
            setCommandOpen(true, trigger.current);
            return;
          }
          if (matchMedia("(min-width: 64rem)").matches) {
            event.preventDefault();
            document.getElementById("app-main")?.focus();
          }
        }}
      >
        <SheetTitle className="sr-only">{label}</SheetTitle>
        <SheetDescription className="sr-only">
          Navigate to another page in this workspace.
        </SheetDescription>
        <SheetClose
          ref={closeButton}
          className="app-shell-icon absolute right-3 top-3.5"
          aria-label="Close navigation"
        >
          <X aria-hidden="true" className="size-5" />
        </SheetClose>
        {children(() => setOpen(false), () => {
          handoffToSearch.current = true;
          setOpen(false);
        })}
      </SheetContent>
    </Sheet>
  );
}
