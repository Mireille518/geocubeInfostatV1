import { Outlet } from "react-router-dom";
import { Sidebar } from "./Sidebar";
import { Topbar } from "./Topbar";
import { MockBanner } from "./MockBanner";

export function AppShell() {
  return (
    <div className="flex h-full w-full">
      <Sidebar />
      <div className="flex min-w-0 flex-1 flex-col">
        <MockBanner />
        <Topbar />
        <main className="flex-1 overflow-y-auto bg-background">
          <div className="mx-auto w-full max-w-screen-2xl px-4 py-6 md:px-6 md:py-8">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}
