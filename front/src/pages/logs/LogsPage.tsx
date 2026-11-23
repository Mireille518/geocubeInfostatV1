import { PageHeader } from "@/components/common/PageHeader";
import { EmptyState } from "@/components/common/EmptyState";
import { ScrollText } from "lucide-react";

export function LogsPage() {
  return (
    <>
      <PageHeader
        title="Journal"
        description="Consulter les événements, avertissements et erreurs des migrations."
      />
      <EmptyState
        icon={ScrollText}
        title="Journal à venir"
        description="Filtres par niveau, table, période ; recherche plein texte (F-P6)."
      />
    </>
  );
}
