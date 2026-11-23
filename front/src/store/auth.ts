import { create } from "zustand";
import { persist } from "zustand/middleware";

export type AuthUser = {
  email: string;
  displayName: string;
};

type AuthState = {
  user: AuthUser | null;
  isAuthenticated: boolean;
  login: (email: string) => void;
  logout: () => void;
};

/**
 * Store d'authentification simulée (mock).
 * AUCUN appel réseau n'est effectué : tout est local, persisté dans localStorage.
 * À remplacer lorsque le backend fournira un endpoint d'authentification.
 */
export const useAuthStore = create<AuthState>()(
  persist(
    (set) => ({
      user: null,
      isAuthenticated: false,
      login: (email: string) => {
        const displayName = email.includes("@") ? email.split("@")[0] : email;
        set({
          user: { email, displayName },
          isAuthenticated: true,
        });
      },
      logout: () => set({ user: null, isAuthenticated: false }),
    }),
    { name: "geocube-auth" },
  ),
);
