# GeoCube Migration

Plateforme Python/Streamlit pour migrer et synchroniser les donnees de la
base geospatiale **GeoCube** (PostgreSQL/PostGIS, ~1,2 To) vers **ClickHouse**
(base colonnaire OLAP).

> Etat actuel : **Phase 2 — Initialisation**. L'application teste les
> connexions source et cible. Les modules d'extraction, transformation
> et chargement arriveront aux phases suivantes.

## 1. Prerequis

- Windows 10/11 ou Linux
- **Python 3.12** (`py -3.12 --version` sous Windows)
- **Git**
- **Docker Desktop** (optionnel pour la phase 2 ; requis pour un
  ClickHouse local a partir de la phase 4)
- Acces reseau a la base PostgreSQL/PostGIS GeoCube (lecture seule)

## 2. Installation (Windows PowerShell)

```powershell
cd F:\BOOSSYY\GEOCUBE\back

# 1. Creer l'environnement virtuel
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Installer les dependances
python -m pip install --upgrade pip
pip install -e .

# 3. Configurer les variables d'environnement
Copy-Item .env.example .env
notepad .env   # renseigner PG_HOST, PG_USER, PG_PASSWORD, PG_DATABASE
```

Options supplementaires :

```powershell
# Support geospatial complet (phase 6, rasters)
pip install -e ".[geo]"

# Tunnel SSH vers GeoCube
pip install -e ".[ssh]"

# Outils de developpement (tests, lint)
pip install -e ".[dev]"
```

## 3. Lancement

```powershell
.\scripts\run-dev.ps1
# ou directement :
streamlit run app.py
```

L'interface est accessible sur http://localhost:8501.

## 4. ClickHouse local (optionnel en phase 2)

```powershell
# Demarrer Docker Desktop prealablement
.\scripts\start-clickhouse.ps1
# Arreter sans perte de donnees :
.\scripts\stop-clickhouse.ps1
```

Puis dans `.env` : `CH_MODE=http`, `CH_HOST=localhost`, `CH_PORT=8123`.

## 5. Structure du projet

```
back/
├── app.py                 # entree Streamlit
├── pyproject.toml
├── .env.example
├── config/                # settings (pydantic) + logging (structlog)
├── core/                  # connecteurs PG/CH, extracteur, loader, ...
├── ui/                    # pages Streamlit
├── metadata/              # etat local SQLite (checkpoints, historique)
├── logs/                  # journaux applicatifs rotatifs
├── scripts/               # PowerShell + Bash
├── docker-compose.yml     # ClickHouse local
└── tests/                 # pytest
```

## 6. Securite

- Connexion PostgreSQL forcee en **lecture seule** au niveau session
  (`SET default_transaction_read_only = on`).
- Aucun `DROP` ni `TRUNCATE` automatique sur la source.
- Les mots de passe sont stockes en `SecretStr` et masques dans les logs.
- Les identifiants ne sont **jamais** ecrits dans le code source.
- Le fichier `.env` est ignore par Git.

## 7. Roadmap

| Phase | Statut | Contenu |
|---|---|---|
| 1 | ✅ | Audit et conception |
| 2 | 🚧 | Scaffolding, connexions testables |
| 3 | ⏳ | Explorateur de schemas, detection PostGIS |
| 4 | ⏳ | POC migration d'une petite table |
| 5 | ⏳ | Moteur par lots, checkpoints, reprise |
| 6 | ⏳ | Transformations geospatiales, rasters |
| 7 | ⏳ | Synchronisation incrementale |
| 8 | ⏳ | UI complete, tableau de bord |
| 9 | ⏳ | Tests de charge |
| 10 | ⏳ | Documentation, deploiement |
