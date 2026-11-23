import { PageHeader } from "@/components/common/PageHeader";
import { EmptyState } from "@/components/common/EmptyState";
import { Database } from "lucide-react";

export function ExplorerPage() {
  return (
    <>
      <PageHeader
        title="Explorateur de données"
        description="Parcourir les bases, schémas, tables et colonnes PostgreSQL disponibles."
      />
      <EmptyState
        icon={Database}
        title="Explorateur à venir"
        description="Arborescence bases → schémas → tables, types de colonnes, aperçu des données (F-P4)."
      />
    </>
  );
}
