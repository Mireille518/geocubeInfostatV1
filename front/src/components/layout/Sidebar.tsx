import { NavLink } from "react-router-dom";
import {
  LayoutDashboard,
  Plug,
  Database,
  Wand2,
  Activity,
  History,
  ScrollText,
  Settings,
  ChevronsLeft,
  ChevronsRight,
  Boxes,
} from "lucide-react";
import { useUiStore } from "@/store/ui";
import { cn } from "@/lib/utils";

type NavItem = {
  to: string;
  label: string;
  icon: typeof LayoutDashboard;
};

const NAV: NavItem[] = [
  { to: "/dashboard", label: "Tableau de bord", icon: LayoutDashboard },
  { to: "/connections", label: "Connexions", icon: Plug },
  { to: "/explorer", label: "Explorateur", icon: Database },
  { to: "/migration/new", label: "Nouvelle migration", icon: Wand2 },
  { to: "/migrations", label: "Suivi en cours", icon: Activity },
  { to: "/history", label: "Historique", icon: History },
  { to: "/logs", label: "Journal", icon: ScrollText },
  { to: "/settings", label: "Paramètres", icon: Settings },
];

export function Sidebar() {
  const collapsed = useUiStore((s) => s.sidebarCollapsed);
  const toggle = useUiStore((s) => s.toggleSidebar);

  return (
    <aside
      className={cn(
        "flex shrink-0 flex-col border-r border-border bg-brand-900 text-slate-100 transition-[width] duration-200",
        collapsed ? "w-16" : "w-60",
      )}
    >
      <div className="flex h-14 items-center gap-2 border-b border-white/10 px-4">
        <div className="flex h-8 w-8 items-center justify-center rounded-md bg-brand-600 text-white">
          <Boxes className="h-5 w-5" />
        </div>
        {!collapsed && (
          <div className="flex flex-col leading-tight">
            <span className="text-sm font-semibold">GeoCube</span>
            <span className="text-[11px] text-slate-400">Migration platform</span>
          </div>
        )}
      </div>

      <nav className="flex-1 overflow-y-auto px-2 py-3">
        <ul className="space-y-0.5">
          {NAV.map(({ to, label, icon: Icon }) => (
            <li key={to}>
              <NavLink
                to={to}
                className={({ isActive }) =>
                  cn(
                    "flex items-center gap-3 rounded-md px-2.5 py-2 text-sm text-slate-200 transition-colors hover:bg-white/5",
                    isActive && "bg-white/10 text-white",
                    collapsed && "justify-center px-0",
                  )
                }
                end={to === "/dashboard"}
                title={collapsed ? label : undefined}
              >
                <Icon className="h-4.5 w-4.5 shrink-0" strokeWidth={1.75} />
                {!collapsed && <span className="truncate">{label}</span>}
              </NavLink>
            </li>
          ))}
        </ul>
      </nav>

      <button
        type="button"
        onClick={toggle}
        className="flex h-10 items-center justify-center border-t border-white/10 text-slate-300 hover:bg-white/5 hover:text-white"
        aria-label={collapsed ? "Déplier la barre latérale" : "Replier la barre latérale"}
      >
        {collapsed ? <ChevronsRight className="h-4 w-4" /> : <ChevronsLeft className="h-4 w-4" />}
      </button>
    </aside>
  );
}
