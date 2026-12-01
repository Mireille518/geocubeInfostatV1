# Déploiement GeoCube Migration sur Streamlit Community Cloud

Ce guide décrit la procédure pour déployer GeoCube Infostat en **mode
démonstration** sur Streamlit Community Cloud (gratuit).

## Pré-requis

- Un compte GitHub (celui qui possède le dépôt cible)
- Le dépôt GitLab reste **la source de vérité** pour le travail quotidien
- Un dépôt GitHub (public ou privé) qui recevra une copie du code

## Limites assumées en mode démo

| Fonctionnalité | Comportement sur SCC |
|---|---|
| Tableau de bord | affiché avec métriques vides |
| Connexions | formulaires visibles, test de connexion échouera (pas d'accès Tailscale / WSL2) |
| Explorateur | nécessite PG pour lister les schémas : échec visible |
| Migration | bouton « Lancer la migration » **désactivé** par le flag `DEMO_MODE` |
| Historique / Validation | nécessitent des données réelles |

**Faniry (ou tout testeur) peut juger l'ergonomie et la navigation, mais
aucune donnée réelle ne transite par SCC.**

## 1. Synchronisation GitLab → GitHub (ta responsabilité)

**Deux méthodes**, choisis la plus simple pour commencer.

### Méthode A — Push manuel ponctuel

```powershell
cd F:\BOOSSYY\GEOCUBE

# Ajouter un remote dédié SCC (sans toucher à origin ni à gitlab)
git remote add github-scc https://github.com/Mireille518/geocubeInfostatV1.git
git remote -v    # vérifie que les 3 remotes existent : gitlab, origin, github-scc

# Pousser la branche main
git push github-scc main
```

**Rien n'est poussé sans que tu lances cette commande toi-même.**

### Méthode B — Mirror automatique (recommandé pour la suite)

Dans GitLab (`gitlab.geomadagascar.org/geomadagascar-data/geocubeinfostat`) :

1. **Settings → Repository → Mirroring repositories**
2. Remplir :
   - Git repository URL : `https://github.com/Mireille518/geocubeInfostatV1.git`
   - Mirror direction : **Push**
   - Authentication method : **Password**
   - Password : un **Personal Access Token GitHub** (scope `repo`) généré sur
     `https://github.com/settings/tokens`
3. Cocher **Keep divergent refs** (optionnel) et **Mirror branches matching
   `main`**
4. **Mirror now**

Après ça, chaque `git push` vers GitLab se réplique automatiquement sur GitHub.

## 2. Création de l'app sur Streamlit Community Cloud

1. Aller sur **https://share.streamlit.io**
2. Se connecter avec le compte GitHub qui possède `geocubeInfostatV1`
3. Cliquer **New app**
4. Renseigner :

   | Champ | Valeur |
   |---|---|
   | Repository | `Mireille518/geocubeInfostatV1` |
   | Branch | `main` |
   | Main file path | `back/app.py` |
   | App URL (sous-domaine) | `geocube-infostat` (ou autre, deviendra `https://geocube-infostat.streamlit.app`) |
   | Python version | 3.12 (SCC lit aussi `back/runtime.txt`) |

5. **Advanced settings → Secrets**, coller :

   ```toml
   [app]
   demo_mode = true
   ```

   C'est le minimum pour que le bandeau démo s'affiche et que le bouton
   « Lancer la migration » soit désactivé.

6. **Deploy!**

## 3. Secrets optionnels (auth OIDC GitLab)

Si tu veux **limiter l'accès** aux membres du groupe `geomadagascar-data`,
ajoute dans les Secrets SCC :

```toml
[app]
demo_mode = true

[auth]
redirect_uri = "https://geocube-infostat.streamlit.app/oauth2callback"
cookie_secret = "<generer : python -c \"import secrets; print(secrets.token_urlsafe(48))\">"
client_id = "<de l'OAuth app GitLab>"
client_secret = "<de l'OAuth app GitLab>"
server_metadata_url = "https://gitlab.geomadagascar.org/.well-known/openid-configuration"
allowed_groups = ["geomadagascar-data"]
```

Pré-requis : créer une OAuth Application sur gitlab.geomadagascar.org :
- **Settings → Applications → Add new application**
- Name : `GeoCube Migration (SCC)`
- Redirect URI : `https://geocube-infostat.streamlit.app/oauth2callback`
- Scopes : `openid`, `profile`, `email`
- Confidential : coché

Copier `Application ID` → `client_id` et `Secret` → `client_secret`.

**Tant que `[auth]` n'est pas renseigné, l'app est publique** (seule
barrière : l'URL `*.streamlit.app`). Sinon, seule la liste blanche
`allowed_groups` entre.

## 4. Vérification après déploiement

Après que SCC a fini le build (log visible dans le dashboard) :

| Test | Attendu |
|---|---|
| `https://geocube-infostat.streamlit.app` | Page « Tableau de bord GeoCube » |
| Bandeau en haut de page | Jaune, « Vous consultez une démonstration… » |
| Sidebar | 4 pages : Tableau de bord, Connexions, Explorateur, Migration |
| Onglet Migration → bouton « Lancer la migration » | **désactivé** avec tooltip « Désactivé en mode démo » |
| Logs SCC (dashboard) | Pas de secret affiché |

## 5. Mise à jour du code

Après chaque modification sur ta branche `main` :

```powershell
# Si tu utilises la méthode A (push manuel) :
cd F:\BOOSSYY\GEOCUBE
git push gitlab main              # push normal vers GitLab
git push github-scc main          # réplication vers GitHub → SCC redéploie

# Si méthode B (mirror auto), un seul push suffit :
git push gitlab main              # GitLab réplique vers GitHub automatiquement
```

SCC redéploie automatiquement en ~1 min après chaque push GitHub.

## 6. Désinstallation / arrêt

Dans le dashboard SCC : **Delete app**. Le code reste sur GitHub.

## 7. Dépannage

| Symptôme | Cause probable | Correction |
|---|---|---|
| SCC build échoue sur `psycopg[binary,pool]` | manque wheel pour la plateforme | ajouter une alternative pure-Python `psycopg[pool]` dans `requirements.txt` |
| App démarre mais écran blanc | `back/app.py` non trouvé | vérifier « Main file path » dans SCC → doit être `back/app.py` |
| Bandeau démo absent | `demo_mode = true` pas dans les Secrets | ajouter la section `[app]` dans Advanced settings → Secrets |
| Erreur `KeyError: auth` au démarrage | `allowed_groups` mal typé | mettre `allowed_groups = ["geomadagascar-data"]` (liste de strings) |
