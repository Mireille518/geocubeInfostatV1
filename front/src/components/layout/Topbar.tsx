import { Bell, LogOut, User } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";
import { useMemo } from "react";
import { useAuthStore } from "@/store/auth";
import { Button } from "@/components/ui/button";
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { cn } from "@/lib/utils";

const TITLES: Record<string, string> = {
  "/dashboard": "Tableau de bord",
  "/connections": "Connexions",
  "/explorer": "Explorateur de données",
  "/migration/new": "Nouvelle migration",
  "/migrations": "Suivi des migrations",
  "/history": "Historique",
  "/logs": "Journal",
  "/settings": "Paramètres",
};

export function Topbar() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const user = useAuthStore((s) => s.user);
  const logout = useAuthStore((s) => s.logout);

  const title = useMemo(() => {
    const exact = TITLES[pathname];
    if (exact) return exact;
    const match = Object.entries(TITLES).find(([p]) => pathname.startsWith(p));
    return match?.[1] ?? "GeoCube";
  }, [pathname]);

  const initials = user?.displayName
    .split(/[.\s_-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase())
    .join("");

  function handleLogout() {
    logout();
    navigate("/login", { replace: true });
  }

  return (
    <header className="flex h-14 shrink-0 items-center justify-between border-b border-border bg-surface px-4 md:px-6">
      <div className="flex min-w-0 items-center gap-3">
        <h1 className="truncate text-base font-semibold text-foreground">{title}</h1>
      </div>

      <div className="flex items-center gap-2">
        <Button variant="ghost" size="icon" aria-label="Notifications" className="relative">
          <Bell className="h-4.5 w-4.5" strokeWidth={1.75} />
          <span className="absolute right-2 top-2 h-1.5 w-1.5 rounded-full bg-brand-500" />
        </Button>

        <DropdownMenu.Root>
          <DropdownMenu.Trigger asChild>
            <button
              type="button"
              className="flex items-center gap-2 rounded-md p-1 pr-2 hover:bg-slate-100"
            >
              <span
                className={cn(
                  "flex h-7 w-7 items-center justify-center rounded-full bg-brand-600 text-xs font-semibold text-white",
                )}
              >
                {initials || <User className="h-3.5 w-3.5" />}
              </span>
              <span className="hidden text-sm sm:inline">{user?.displayName ?? "—"}</span>
            </button>
          </DropdownMenu.Trigger>
          <DropdownMenu.Portal>
            <DropdownMenu.Content
              align="end"
              sideOffset={6}
              className="z-50 min-w-[180px] animate-fade-in rounded-lg border border-border bg-surface p-1 shadow-popover"
            >
              <div className="px-2 py-1.5">
                <div className="text-sm font-medium">{user?.displayName}</div>
                <div className="text-xs text-muted">{user?.email}</div>
              </div>
              <DropdownMenu.Separator className="my-1 h-px bg-border" />
              <DropdownMenu.Item
                onSelect={handleLogout}
                className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm outline-none hover:bg-slate-100 data-[highlighted]:bg-slate-100"
              >
                <LogOut className="h-4 w-4" />
                Se déconnecter
              </DropdownMenu.Item>
            </DropdownMenu.Content>
          </DropdownMenu.Portal>
        </DropdownMenu.Root>
      </div>
    </header>
  );
}
