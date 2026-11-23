# GeoCube — Frontend

Interface React/TypeScript de pilotage de migration PostgreSQL/PostGIS → ClickHouse.

## Démarrage rapide (Windows PowerShell)

```powershell
cd F:\BOOSSYY\GEOCUBE\front
npm install
Copy-Item .env.example .env
npm run dev
```

L'interface s'ouvre sur **http://localhost:5173**. Identifiant/mot de passe : n'importe
quoi (mode simulation).

## Scripts

| Commande            | Description                                    |
| ------------------- | ---------------------------------------------- |
| `npm run dev`       | Serveur de développement Vite (HMR)            |
| `npm run build`     | Build de production dans `dist/`               |
| `npm run preview`   | Prévisualise le build local                    |
| `npm run typecheck` | Vérification TypeScript sans émettre           |
| `npm run lint`      | ESLint                                         |
| `npm run format`    | Prettier                                       |

## Variables d'environnement

Copiées depuis `.env.example` :

| Variable                  | Rôle                                               |
| ------------------------- | -------------------------------------------------- |
| `VITE_API_MODE`           | `mock` (données fictives) \| `http` (backend réel) |
| `VITE_API_BASE_URL`       | URL du backend (utilisée si `VITE_API_MODE=http`)  |
| `VITE_SHOW_MOCK_BANNER`   | Affiche le bandeau « Mode simulation »             |

## Architecture

```
src/
├── main.tsx · App.tsx · router.tsx
├── styles/globals.css              Tokens CSS + Tailwind
├── lib/
│   ├── utils.ts · config.ts
│   └── (api/ et mocks/ ajoutés en F-P2)
├── store/
│   ├── auth.ts                     Authentification simulée (zustand)
│   └── ui.ts                       État UI (sidebar)
├── components/
│   ├── ui/                         Primitives : Button, Card, Input, Label, Badge
│   ├── layout/                     AppShell, Sidebar, Topbar, MockBanner
│   └── common/                     PageHeader, EmptyState
└── pages/
    ├── login/                      Login simulé
    ├── dashboard/
    ├── connections/
    ├── explorer/
    ├── migration-wizard/
    ├── migrations/
    ├── history/
    ├── logs/
    ├── settings/
    └── NotFoundPage.tsx
```

## Roadmap frontend

| Phase | Statut | Contenu                                                               |
| ----- | ------ | --------------------------------------------------------------------- |
| F-P1  | 🚧     | Scaffolding, routing, AppShell, login, pages vides                    |
| F-P2  | ⏳     | Bibliothèque UI étendue (Dialog, Table, Select, Tabs), MockApi, types |
| F-P3  | ⏳     | Dashboard + Connexions fonctionnels                                   |
| F-P4  | ⏳     | Explorateur + Assistant de migration                                  |
| F-P5  | ⏳     | Suivi temps réel + Historique                                         |
| F-P6  | ⏳     | Logs + Paramètres + polish responsive + tests                         |
| F-P7  | ⏳     | Bascule MockApi → HttpApi quand le backend expose son API REST        |
```
