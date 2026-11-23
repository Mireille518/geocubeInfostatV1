import { PageHeader } from "@/components/common/PageHeader";
import { EmptyState } from "@/components/common/EmptyState";
import { History } from "lucide-react";

export function HistoryPage() {
  return (
    <>
      <PageHeader
        title="Historique"
        description="Migrations précédemment exécutées et leurs résultats."
      />
      <EmptyState
        icon={History}
        title="Historique à venir"
        description="Tableau avec recherche, filtres, détail de chaque migration passée (F-P5)."
      />
    </>
  );
}
