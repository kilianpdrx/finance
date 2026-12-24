"use client";

import { usePathname } from "next/navigation";
import { Menu, Eye, EyeOff } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ThemeToggle } from "./theme-toggle";
import { QuitButton } from "./quit-button";
import { DateRangePicker } from "./date-range-picker";
import { NAV_ITEMS } from "@/lib/nav";
import { usePrivacyStore } from "@/lib/stores";
import { useAppVersion } from "@/lib/api/hooks";

function pageTitle(pathname: string) {
  if (pathname === "/") return "Tableau de bord";
  const match = NAV_ITEMS.find((i) => i.href !== "/" && pathname.startsWith(i.href));
  return match?.label ?? "Finance";
}

export function Topbar({ onMenuClick }: { onMenuClick: () => void }) {
  const pathname = usePathname();
  const { hidden, toggle } = usePrivacyStore();
  // The desktop app stops its servers when its window closes: no « Quitter »
  // there (its shutdown route would only refuse). Until the build is known its
  // place is kept empty — nothing shifts when it appears, and it never flashes
  // in the desktop app. While the backend cannot be reached it stays empty: the
  // button only asks the backend to stop everything, and would claim it did.
  const { data: build } = useAppVersion();

  // Period picker lives only where the date range actually drives the data.
  const showPeriod = pathname === "/" || pathname.startsWith("/analyses");

  return (
    <header className="sticky top-0 z-30 flex h-16 items-center gap-2 border-b border-border bg-background/80 px-4 backdrop-blur-md sm:px-6">
      <Button variant="ghost" size="icon" className="lg:hidden" onClick={onMenuClick} aria-label="Menu">
        <Menu className="size-5" />
      </Button>

      <h1 className="min-w-0 truncate text-base font-semibold tracking-tight sm:text-lg">{pageTitle(pathname)}</h1>

      <div className="ml-auto flex shrink-0 items-center gap-1 sm:gap-2">
        {showPeriod && <DateRangePicker />}
        <Button
          variant="ghost"
          size="icon"
          onClick={toggle}
          aria-label={hidden ? "Afficher les montants" : "Masquer les montants"}
        >
          {hidden ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
        </Button>
        <ThemeToggle />
        {build ? !build.is_desktop && <QuitButton /> : <span aria-hidden className="size-9 shrink-0" data-testid="quit-placeholder" />}
      </div>
    </header>
  );
}
