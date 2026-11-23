import { TriangleAlert } from "lucide-react";
import { config, isMockMode } from "@/lib/config";

export function MockBanner() {
  if (!isMockMode() || !config.showMockBanner) return null;

  return (
    <div className="flex items-center justify-center gap-2 bg-warning-50 px-4 py-2 text-sm text-warning-700 ring-1 ring-inset ring-warning-500/20">
      <TriangleAlert className="h-4 w-4 shrink-0" />
      <span>
        <strong className="font-semibold">Mode simulation</strong> — les données affichées sont
        fictives et aucune migration réelle n'est effectuée.
      </span>
    </div>
  );
}
