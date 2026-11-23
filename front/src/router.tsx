import { Navigate, Outlet, createBrowserRouter, useLocation } from "react-router-dom";
import { AppShell } from "@/components/layout/AppShell";
import { useAuthStore } from "@/store/auth";
import { LoginPage } from "@/pages/login/LoginPage";
import { DashboardPage } from "@/pages/dashboard/DashboardPage";
import { ConnectionsPage } from "@/pages/connections/ConnectionsPage";
import { ExplorerPage } from "@/pages/explorer/ExplorerPage";
import { MigrationWizardPage } from "@/pages/migration-wizard/MigrationWizardPage";
import { MigrationsPage } from "@/pages/migrations/MigrationsPage";
import { HistoryPage } from "@/pages/history/HistoryPage";
import { LogsPage } from "@/pages/logs/LogsPage";
import { SettingsPage } from "@/pages/settings/SettingsPage";
import { NotFoundPage } from "@/pages/NotFoundPage";

function RequireAuth() {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const location = useLocation();
  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location }} replace />;
  }
  return <Outlet />;
}

export const router = createBrowserRouter([
  { path: "/login", element: <LoginPage /> },
  {
    element: <RequireAuth />,
    children: [
      {
        element: <AppShell />,
        children: [
          { index: true, element: <Navigate to="/dashboard" replace /> },
          { path: "dashboard", element: <DashboardPage /> },
          { path: "connections", element: <ConnectionsPage /> },
          { path: "explorer", element: <ExplorerPage /> },
          { path: "migration/new", element: <MigrationWizardPage /> },
          { path: "migrations", element: <MigrationsPage /> },
          { path: "history", element: <HistoryPage /> },
          { path: "logs", element: <LogsPage /> },
          { path: "settings", element: <SettingsPage /> },
        ],
      },
    ],
  },
  { path: "*", element: <NotFoundPage /> },
]);
