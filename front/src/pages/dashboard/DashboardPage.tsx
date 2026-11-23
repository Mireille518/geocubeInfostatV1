import { PageHeader } from "@/components/common/PageHeader";
import { EmptyState } from "@/components/common/EmptyState";
import { LayoutDashboard } from "lucide-react";

export function DashboardPage() {
  return (
    <>
      <PageHeader
        title="Vue d'ensemble"
        description="Suivi global des connexions, des tables disponibles et des migrations en cours."
      />
      <EmptyState
        icon={LayoutDashboard}
        title="Tableau de bord en préparation"
        description="Les indicateurs seront alimentés à la phase suivante (F-P3) avec des données de démonstration : connexions, volumes, migrations récentes, graphiques."
      />
    </>
  );
}
