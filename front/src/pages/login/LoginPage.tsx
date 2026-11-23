import { useState, type FormEvent } from "react";
import { useNavigate, useLocation, Navigate } from "react-router-dom";
import { Boxes, LogIn, TriangleAlert } from "lucide-react";
import { useAuthStore } from "@/store/auth";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type LocationState = { from?: { pathname?: string } } | null;

export function LoginPage() {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const login = useAuthStore((s) => s.login);
  const navigate = useNavigate();
  const location = useLocation();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  if (isAuthenticated) {
    return <Navigate to="/dashboard" replace />;
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);

    if (!email.trim() || !password) {
      setError("Veuillez renseigner un identifiant et un mot de passe.");
      return;
    }

    setSubmitting(true);
    // Simule une latence réseau.
    await new Promise((r) => setTimeout(r, 400));
    login(email.trim());
    setSubmitting(false);

    const dest = (location.state as LocationState)?.from?.pathname ?? "/dashboard";
    navigate(dest, { replace: true });
  }

  return (
    <div className="flex h-full w-full items-center justify-center bg-gradient-to-br from-brand-900 via-brand-800 to-brand-700 p-4">
      <div className="w-full max-w-md">
        <div className="mb-6 flex items-center gap-3 text-white">
          <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-white/10 ring-1 ring-white/20">
            <Boxes className="h-6 w-6 text-brand-300" />
          </div>
          <div>
            <div className="text-lg font-semibold">GeoCube Migration</div>
            <div className="text-xs text-brand-200">PostgreSQL / PostGIS → ClickHouse</div>
          </div>
        </div>

        <div className="rounded-xl border border-border bg-surface p-6 shadow-popover">
          <h1 className="text-lg font-semibold">Connexion</h1>
          <p className="mt-1 text-sm text-muted">
            Accédez à votre espace de pilotage des migrations.
          </p>

          <form onSubmit={handleSubmit} className="mt-5 flex flex-col gap-4">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="email">Identifiant</Label>
              <Input
                id="email"
                type="text"
                autoComplete="username"
                placeholder="prenom.nom@exemple.fr"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                disabled={submitting}
                required
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="password">Mot de passe</Label>
              <Input
                id="password"
                type="password"
                autoComplete="current-password"
                placeholder="••••••••"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                disabled={submitting}
                required
              />
            </div>

            {error && (
              <div className="flex items-center gap-2 rounded-md bg-danger-50 px-3 py-2 text-sm text-danger-700 ring-1 ring-inset ring-danger-500/20">
                <TriangleAlert className="h-4 w-4 shrink-0" />
                {error}
              </div>
            )}

            <Button type="submit" disabled={submitting} className="mt-1">
              <LogIn className="h-4 w-4" />
              {submitting ? "Connexion…" : "Se connecter"}
            </Button>
          </form>

          <div className="mt-5 rounded-md bg-warning-50 px-3 py-2 text-xs text-warning-700 ring-1 ring-inset ring-warning-500/20">
            <strong className="font-semibold">Mode simulation&nbsp;:</strong> n'importe quel
            identifiant et mot de passe non vide sera accepté. Aucun appel réseau n'est effectué.
          </div>
        </div>

        <p className="mt-4 text-center text-xs text-brand-200">
          © {new Date().getFullYear()} GeoCube — Plateforme interne
        </p>
      </div>
    </div>
  );
}
