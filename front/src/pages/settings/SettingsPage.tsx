import { PageHeader } from "@/components/common/PageHeader";
import { EmptyState } from "@/components/common/EmptyState";
import { Settings } from "lucide-react";

export function SettingsPage() {
  return (
    <>
      <PageHeader
        title="Paramètres"
        description="Préférences d'affichage, notifications et options de la plateforme."
      />
      <EmptyState
        icon={Settings}
        title="Paramètres à venir"
        description="Préférences utilisateur, notifications, options d'affichage (F-P6)."
      />
    </>
  );
}
