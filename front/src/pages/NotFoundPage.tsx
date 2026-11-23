import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";

export function NotFoundPage() {
  return (
    <div className="flex h-full w-full flex-col items-center justify-center bg-background px-4 text-center">
      <div className="text-5xl font-semibold text-brand-900">404</div>
      <p className="mt-3 text-base text-muted">Cette page n'existe pas.</p>
      <Button asChild className="mt-6">
        <Link to="/dashboard">Retour au tableau de bord</Link>
      </Button>
    </div>
  );
}
