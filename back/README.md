# GeoCube Migration

Plateforme Python/Streamlit pour migrer et synchroniser les donnees de la
base geospatiale **GeoCube** (PostgreSQL/PostGIS, ~1,2 To) vers **ClickHouse**
(base colonnaire OLAP).

> Etat actuel : **Phase 2 — Initialisation**. L'application teste les
> connexions source et cible. Les modules d'extraction, transformation
> et chargement arriveront aux phases suivantes.

## 1. Prerequis

- Windows 10/11 cote application Python
- **WSL2 + Ubuntu** pour ClickHouse Server (voir section 4)
- **Python 3.12** (`py -3.12 --version` sous Windows)
- **Git**
- Acces reseau a la base PostgreSQL/PostGIS GeoCube (lecture seule),
  par exemple via Tailscale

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

## 4. ClickHouse sous WSL2 (Ubuntu)

Ce projet n'utilise **pas** Docker. ClickHouse Server est installe
directement dans la distribution Ubuntu WSL2, et l'application Python
tournant sous Windows s'y connecte en TCP.

### Installation (une seule fois, dans Ubuntu WSL2)

```bash
# 1. Depot officiel ClickHouse
sudo apt-get update
sudo apt-get install -y apt-transport-https ca-certificates curl gnupg
curl -fsSL 'https://packages.clickhouse.com/rpm/lts/repodata/repomd.xml.key' \
    | sudo gpg --dearmor -o /usr/share/keyrings/clickhouse-keyring.gpg
echo "deb [signed-by=/usr/share/keyrings/clickhouse-keyring.gpg] https://packages.clickhouse.com/deb stable main" \
    | sudo tee /etc/apt/sources.list.d/clickhouse.list
sudo apt-get update

# 2. Installation (il demandera un mot de passe pour l'utilisateur 'default')
sudo apt-get install -y clickhouse-server clickhouse-client

# 3. Faire ecouter ClickHouse sur toutes les interfaces afin que Windows
#    puisse joindre WSL2 (par defaut il n'ecoute que 127.0.0.1).
sudo tee /etc/clickhouse-server/config.d/listen.xml > /dev/null <<'EOF'
<clickhouse>
    <listen_host>0.0.0.0</listen_host>
</clickhouse>
EOF

# 4. Demarrer (service classique ; WSL2 n'a pas systemd par defaut)
sudo service clickhouse-server start
```

### Verification cote Ubuntu

```bash
# Statut
sudo service clickhouse-server status

# Client SQL interactif (verifier la connexion locale)
clickhouse-client --query "SELECT version()"

# Logs recents
sudo tail -n 40 /var/log/clickhouse-server/clickhouse-server.log
```

### Verification cote Windows

```powershell
# Trouver l'IP de WSL2 (change a chaque reboot WSL)
.\scripts\get-wsl-ip.ps1

# Mettre a jour CH_HOST dans .env automatiquement
.\scripts\get-wsl-ip.ps1 -UpdateEnv

# Tester TCP + HTTP /ping + version()
.\scripts\check-clickhouse-wsl.ps1
```

### Config `.env` recommandee (Windows 10)

```
CH_MODE=http
CH_HOST=<IP-WSL>        # ex: 172.21.1.42 ; voir get-wsl-ip.ps1
CH_PORT=8123
CH_USER=default
CH_PASSWORD=<votre-mdp-defini-a-l-install>
CH_DATABASE=geocube
```

> Sur Windows 11 + WSL2 recent, `localhost` fonctionne souvent grace au
> localhost-forwarding. Sur Windows 10 c'est rarement le cas :
> privilegiez l'IP WSL.

### Resolution des problemes

| Symptome | Cause probable | Correction |
|---|---|---|
| `Test-NetConnection` retourne `False` | ClickHouse arrete | `sudo service clickhouse-server start` |
| TCP OK mais `/ping` KO | ClickHouse ecoute en 127.0.0.1 seulement | Verifier `listen.xml` et redemarrer |
| Connexion refusee apres `wsl --shutdown` | IP WSL a change | Relancer `.\scripts\get-wsl-ip.ps1 -UpdateEnv` |
| `Authentication failed` | mdp `default` inconnu | `sudo nano /etc/clickhouse-server/users.d/default-password.xml` puis restart |
| Lenteur / timeout | Pare-feu Windows | Autoriser `vmmem`/WSL dans Defender Firewall |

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
