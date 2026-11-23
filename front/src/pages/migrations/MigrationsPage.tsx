import { PageHeader } from "@/components/common/PageHeader";
import { EmptyState } from "@/components/common/EmptyState";
import { Activity } from "lucide-react";

export function MigrationsPage() {
  return (
    <>
      <PageHeader
        title="Suivi des migrations"
        description="Progression en temps réel des migrations en cours d'exécution."
      />
      <EmptyState
        icon={Activity}
        title="Suivi temps réel à venir"
        description="Barres de progression, débit, lignes traitées, durée, erreurs par migration (F-P5)."
      />
    </>
  );
}
