import { PageHeader } from "@/components/common/PageHeader";
import { EmptyState } from "@/components/common/EmptyState";
import { Plug } from "lucide-react";

export function ConnectionsPage() {
  return (
    <>
      <PageHeader
        title="Connexions"
        description="Gérer les accès aux bases PostgreSQL/PostGIS (source) et ClickHouse (destination)."
      />
      <EmptyState
        icon={Plug}
        title="Interface de gestion des connexions à venir"
        description="Formulaires PostgreSQL et ClickHouse, test de disponibilité, indicateur de statut (F-P3)."
      />
    </>
  );
}
