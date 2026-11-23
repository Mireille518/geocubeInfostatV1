import { PageHeader } from "@/components/common/PageHeader";
import { EmptyState } from "@/components/common/EmptyState";
import { Wand2 } from "lucide-react";

export function MigrationWizardPage() {
  return (
    <>
      <PageHeader
        title="Nouvelle migration"
        description="Assistant guidé pour configurer et lancer une migration."
      />
      <EmptyState
        icon={Wand2}
        title="Assistant de migration à venir"
        description="7 étapes : source, cible, tables, mapping, paramètres, récapitulatif, validation (F-P4)."
      />
    </>
  );
}
