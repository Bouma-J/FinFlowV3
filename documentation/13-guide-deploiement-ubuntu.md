# 13 — Guide de déploiement Ubuntu (production)

Guide pas à pas pour déployer **FIN_FLOW** sur **Ubuntu Server 22.04, 24.04 ou 26.04 LTS**, avec Docker Compose, reverse-proxy TLS et l’ensemble des outils nécessaires.

**Dépôt Git :** [https://github.com/Bouma-J/FinFlowV3](https://github.com/Bouma-J/FinFlowV3)<br>
**Clone (dépôt public) :** `git clone https://github.com/Bouma-J/FinFlowV3.git`

Pour la vue d’ensemble multi-environnements (Compose démo, Kubernetes, bare metal), voir aussi [04 — Guide de déploiement](04-guide-deploiement.md).

### Installation assistée (recommandée)

Deux scripts interactifs au choix :

| Script | Cas d’usage | Accès |
|--------|-------------|--------|
| [`deploy/ubuntu-install.sh`](../deploy/ubuntu-install.sh) | Domaines internes, filtrage LAN | `http://finflow.…` |
| [`deploy/ubuntu-install-ip.sh`](../deploy/ubuntu-install-ip.sh) | Réseau local / IP privée seule | `http://<IP>/` ou HTTPS auto-signé |
| [`deploy/ubuntu-deploy-local.sh`](../deploy/ubuntu-deploy-local.sh) | Installation ou mise à jour depuis un ZIP extrait, sans Git | LAN |
| [`deploy/tls-ip/enable-ip-tls.sh`](../deploy/tls-ip/enable-ip-tls.sh) | HTTPS sur une install IP déjà en place | `https://<IP>/` |
| [`deploy/ubuntu-update.sh`](../deploy/ubuntu-update.sh) | **Mise à jour** d’une instance déjà en prod | — |

#### Déploiement depuis un ZIP local (sans Git)

Le ZIP source ne contient ni `.git`, ni secrets, ni base de données. Après l'avoir
transféré et extrait sur le serveur, lancez le script depuis le répertoire
`FinFlowV3` extrait :

```bash
unzip FinFlowV3-<commit>.zip -d /tmp/finflow-release
cd /tmp/finflow-release/FinFlowV3

# Première installation — adresse IP privée
sudo bash deploy/ubuntu-deploy-local.sh --install-ip /opt/finflow

# Ou première installation — noms DNS internes
sudo bash deploy/ubuntu-deploy-local.sh --install-domain /opt/finflow

# Mise à jour d'une instance existante
sudo bash deploy/ubuntu-deploy-local.sh --update /opt/finflow
```

Le mode `--update` crée et vérifie d’abord un snapshot chiffré complet, synchronise
le code en préservant `.env`, les données, les volumes et les marqueurs LAN/TLS,
puis reconstruit les images, applique les migrations et vérifie la santé. Sur une
installation créée sans Git, relancez `ubuntu-deploy-local.sh --update`
depuis le ZIP extrait. Conservez la phrase de chiffrement des sauvegardes
hors du serveur. Le script local n'envoie
pas les fichiers `.env`, bases SQLite, certificats locaux, dépendances Node ou
journaux présents dans le dossier source.

**Avec des noms DNS internes (les ports restent limités au LAN) :**

```bash
# depuis le dépôt cloné avec un accès GitHub autorisé :
sudo bash deploy/ubuntu-install.sh
```

**Par adresse IP privée (sans domaine — HTTP, ou HTTPS auto-signé) :**

```bash
# depuis le dépôt cloné avec un accès GitHub autorisé :
sudo bash deploy/ubuntu-install-ip.sh
```

**Mise à jour (instance déjà déployée) :**

```bash
sudo git clone https://github.com/Bouma-J/FinFlowV3.git /opt/finflow-update
sudo bash /opt/finflow-update/deploy/ubuntu-update.sh
# ensuite :
sudo finflow-update
```

L’update vérifie un snapshot chiffré complet avant de modifier le code ; si sa création ou sa vérification échoue, l’application n’est pas mise à jour. Il contrôle ensuite l’API, le frontend, PostgreSQL, Redis et les services Celery. Un échec interrompt l’opération et affiche la révision précédente ainsi que le snapshot à restaurer si le schéma a changé. Il n’y a pas de retour arrière automatique des migrations. Les deux installateurs limitent les ports d’entrée au CIDR LAN saisi. Le mode IP lie aussi MinIO à l’adresse IP privée de FinFlow ; le filtre Docker `DOCKER-USER` protège ce port, car les ports publiés par Docker ne sont pas filtrés de façon fiable par UFW seul. Le profil IP+TLS place MinIO derrière Nginx sur `127.0.0.1:19000`.

#### Reprise d’une installation interrompue

Après un échec de l’installateur IP, reprenez à partir du `.env` conservé :

```bash
sudo bash /opt/finflow/deploy/ubuntu-install-ip.sh --resume /opt/finflow
```

Pour une ancienne instance dont la sauvegarde installée est trop ancienne, lancez l’updater depuis une copie récente du dépôt. Il actualise uniquement les outils de sauvegarde, crée et vérifie le snapshot, puis reprend le déploiement :

```bash
sudo bash /opt/finflow-update/deploy/ubuntu-update.sh /opt/finflow
```

---

## 1. Architecture déployée

| Composant | Rôle | Conteneur / service |
|-----------|------|---------------------|
| Frontend (Nginx) | SPA React + proxy `/api` | `frontend` |
| Backend (Gunicorn) | API Django / DRF | `backend` |
| Celery worker | Tâches async (e-mails, contrats, CBS…) | `worker` |
| Celery beat | Planification périodique | `beat` |
| PostgreSQL 16 | Base de données | `db` |
| Redis 7 | Broker Celery + cache | `redis` |
| MinIO | Stockage GED / contrats (S3) | `minio` |
| Nginx hôte | Reverse-proxy LAN, TLS interne optionnel | hors Compose |

Flux navigateur typique sur le réseau local :

```text
LAN autorisé → Nginx (80/443) → frontend:80 → API / SPA
                       ↘ MinIO:9000 (URLs présignées fichiers)
```

---

## 2. Prérequis matériel

| Ressource | Minimum | Recommandé (prod légère) |
|-----------|---------|---------------------------|
| CPU | 2 vCPU | 4 vCPU |
| RAM | 8 Go | 16 Go |
| Disque | 40 Go SSD | 80 Go+ SSD |
| OS | Ubuntu 22.04 / 24.04 / 26.04 LTS 64-bit | idem |
| Docker Compose | 2.24.4 minimum (`!override` requis par les fichiers Compose) | version stable fournie par le dépôt Docker |
| Réseau | IP privée et CIDR LAN connus | segmentation réseau dédiée |

Ports à prévoir (firewall) :

| Port | Usage |
|------|--------|
| 22 | SSH |
| 80 | HTTP (application) — CIDR LAN uniquement |
| 443 | HTTPS (application) — CIDR LAN uniquement |
| 9000 | MinIO API (fichiers présignés) — CIDR LAN uniquement |
| 9001 | Console MinIO — **ne pas exposer** en prod (SSH tunnel uniquement) |

---

## 3. Outils système à installer

Connectez-vous en SSH (utilisateur avec `sudo`).

### 3.1 Mise à jour et paquets de base

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y \
  ca-certificates \
  curl \
  wget \
  gnupg \
  lsb-release \
  apt-transport-https \
  software-properties-common \
  git \
  unzip \
  jq \
  htop \
  net-tools \
  openssl \
  ufw \
  fail2ban \
  nginx
```

| Outil | Utilité |
|-------|---------|
| `git` | Récupération du code |
| `curl` / `wget` / `jq` | Tests health, scripts |
| `openssl` | Secrets, TLS |
| `ufw` | Pare-feu |
| `fail2ban` | Protection SSH |
| `nginx` | Reverse-proxy LAN ; TLS interne si certificat disponible |
| `htop` | Supervision rapide |

### 3.2 Docker Engine + Compose v2 (plugin officiel)

```bash
# Dépôt Docker officiel
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg

echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
  https://download.docker.com/linux/ubuntu \
  $(. /etc/os-release && echo \"$VERSION_CODENAME\") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io \
  docker-buildx-plugin docker-compose-plugin

# Démarrage auto
sudo systemctl enable --now docker

# (Optionnel) lancer Docker sans sudo
sudo usermod -aG docker "$USER"
# Puis se déconnecter / reconnecter
```

Vérification :

```bash
docker --version
docker compose version
docker run --rm hello-world
```

### 3.3 Pare-feu UFW

Les installateurs configurent UFW à partir du CIDR LAN saisi et installent un filtre `DOCKER-USER` persistant pour le port MinIO. Ne remplacez pas ces règles par `ufw allow 22/tcp`, `ufw allow 80/tcp` ou des règles équivalentes sans source : elles ouvriraient ces ports à toutes les adresses. Le port `9001` (console MinIO), PostgreSQL `5432` et Redis `6379` ne sont jamais ouverts au réseau.

### 3.4 Fail2ban (SSH)

```bash
sudo systemctl enable --now fail2ban
sudo fail2ban-client status sshd
```

### 3.5 Noms DNS internes (facultatif)

Pour l'accès LAN, utilisez le DNS interne de l'organisation ou un nom local résolu par les postes clients. Aucun enregistrement DNS public ni challenge Let’s Encrypt n'est requis.

Les noms doivent pointer vers l'adresse privée du serveur. Si vous utilisez le fichier `/etc/hosts`, ajoutez les entrées sur chaque poste client, pas seulement sur le serveur :

| Type | Nom | Valeur | Où le configurer |
|------|-----|--------|------------------|
| A | `finflow.intra` | IP privée du serveur FinFlow | DNS interne |
| A | `minio.finflow.intra` | IP privée du serveur FinFlow | DNS interne |

Vérification depuis n’importe quelle machine :

```bash
dig +short finflow.intra
# doit renvoyer l’adresse privée du serveur
```

> **Exception lab / sans DNS :** vous pouvez ajouter une ligne dans `/etc/hosts` **sur chaque PC client** (celui du navigateur) :
> `IP_DU_SERVEUR  finflow.local minio.local`

> **Déploiement LAN pris en charge :** pour créer une instance, utilisez l’un
> des deux installateurs en haut de ce guide. Les exemples manuels des sections
> 4 à 9 expliquent les paramètres Compose, mais ne remplacent pas l’installateur
> et peuvent contourner la restriction LAN ou les contrôles de sauvegarde.


---

## 4. Récupération du projet

Dépôt officiel : **https://github.com/Bouma-J/FinFlowV3.git**

```bash
sudo git clone https://github.com/Bouma-J/FinFlowV3.git /opt/finflow
```

Après l’installation, mettez le projet à jour depuis une copie propre, sans `git pull` dans `/opt/finflow` :

```bash
sudo git clone https://github.com/Bouma-J/FinFlowV3.git /opt/finflow-update
sudo bash /opt/finflow-update/deploy/ubuntu-update.sh
```

Structure attendue à la racine : `docker-compose.yml`, `backend/`, `frontend/`, `documentation/`.

---

## 5. Fichier `.env` de production

Créer `/opt/finflow/.env` (ne jamais le committer) :

```bash
cd /opt/finflow
cp .env.example .env
chmod 600 .env
nano .env
```

Exemple minimal production :

```env
# --- Django ---
DJANGO_SECRET_KEY=REMPLACER_PAR_UNE_CLE_LONGUE_ALEATOIRE
DJANGO_DEBUG=False
DJANGO_ALLOWED_HOSTS=finflow.intra,localhost,127.0.0.1,backend
DJANGO_SECURE_SSL_REDIRECT=False
DJANGO_CORS_ALLOWED_ORIGINS=http://finflow.intra

# --- Seed (toujours 0 en prod) ---
SEED_DEMO=0

# --- MinIO (changer les mots de passe par défaut) ---
MINIO_ROOT_USER=finflow_minio_admin
MINIO_ROOT_PASSWORD=MotDePasseMinIOTresLong!

AWS_S3_CUSTOM_DOMAIN=minio.finflow.intra
AWS_S3_URL_PROTOCOL=http:

# --- E-mail global (repli) ; chaque filiale peut avoir son SMTP en UI ---
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.intra
EMAIL_PORT=587
EMAIL_USE_TLS=True
EMAIL_USE_SSL=False
EMAIL_HOST_USER=noreply@finflow.intra
EMAIL_HOST_PASSWORD=********
DEFAULT_FROM_EMAIL=FIN_FLOW <noreply@finflow.intra>
FRONTEND_BASE_URL=http://finflow.intra

# Images sélectionnées à l'installation ; utiliser des versions ou digests approuvés.
# Les images MinIO (serveur et client mcli) doivent être joignables depuis le serveur.
# Silo fournit les deux binaires ; le client s'appelle mcli.
POSTGRES_IMAGE=postgres:16-alpine
REDIS_IMAGE=redis:7-alpine
MINIO_IMAGE=pgsty/silo:RELEASE.2026-10-26T00-00-00Z
MINIO_CLIENT_IMAGE=pgsty/silo:RELEASE.2026-10-26T00-00-00Z
PYTHON_BASE_IMAGE=python:3.12-slim
NODE_BUILD_IMAGE=node:24-alpine
NGINX_RUNTIME_IMAGE=nginx:1.30-alpine

# En production Ubuntu : vérifier les certificats SMTP
SMTP_SSL_VERIFY=1

# Chiffrement au repos (mots de passe SMTP filiale) — généré par ubuntu-install.sh
# Ne pas régénérer après avoir enregistré des SMTP en UI.
# FIELD_ENCRYPTION_KEY=$(openssl rand -base64 32 | tr '+/' '-_')
FIELD_ENCRYPTION_KEY=
```

Générer une clé secrète :

```bash
openssl rand -base64 48
```

Clé Fernet (chiffrement SMTP) :

```bash
openssl rand -base64 32 | tr '+/' '-_'
```

Les installateurs génèrent le `.env` et sélectionnent les surcharges Compose. Pour un déploiement existant, ne remplacez pas manuellement ses mots de passe ou URL : utilisez `finflow-update` après avoir vérifié les paramètres d'images.

---

## 6. Compose production

Le dépôt fournit déjà [`docker-compose.prod.yml`](../docker-compose.prod.yml) : il surcharge les secrets, force `SEED_DEMO=0`, `SMTP_SSL_VERIFY=1`, injecte `EMAIL_*` / `FIELD_ENCRYPTION_KEY` dans **backend + worker + beat**, et expose le frontend ainsi que MinIO localement. Le mode IP remplace la publication MinIO en HTTP par l'adresse LAN du serveur ; le profil IP+TLS le remet sur `127.0.0.1` derrière Nginx.

Ajouter dans `.env` :

```env
POSTGRES_PASSWORD=MotDePassePostgresTresLong!
AWS_S3_CUSTOM_DOMAIN=minio.finflow.intra
AWS_S3_URL_PROTOCOL=http:
```

Alias pratique :

```bash
echo "alias finflow='docker compose -f docker-compose.yml -f docker-compose.prod.yml'" >> ~/.bashrc
source ~/.bashrc
```

---

## 7. Premier démarrage de la stack

```bash
cd /opt/finflow

# Avec le fichier prod (sinon : docker compose up -d --build)
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build

# Suivre le boot
docker compose -f docker-compose.yml -f docker-compose.prod.yml ps
docker compose -f docker-compose.yml -f docker-compose.prod.yml logs -f backend
```

Au démarrage du `backend` :

1. Attente PostgreSQL
2. Création du bucket MinIO `finflow-documents`
3. Migrations Django + `collectstatic`
4. Seed **désactivé** (`SEED_DEMO=0`)

Vérifications locales :

```bash
curl -sS http://127.0.0.1:8080/api/v1/health/
# → {"status":"ok","ready":true,...}
```

Créer le premier administrateur Groupe (`createsuperuser` positionne `is_group_level=True`) :

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec backend \
  python manage.py createsuperuser
```

Si un superuser existant apparaît comme filiale, corriger :

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec backend \
  python manage.py shell -c "from django.contrib.auth import get_user_model; u=get_user_model().objects.get(username='Admin'); u.is_group_level=True; u.tenant=None; u.agency=None; u.save(); print(u.username, u.is_group_level)"
```

Ou peupler une démo **uniquement en UAT** :

```bash
SEED_DEMO=1 docker compose -f docker-compose.yml -f docker-compose.prod.yml \
  exec backend python manage.py seed_demo
```

Synchroniser les packs de rôles filiale :

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec backend \
  python manage.py sync_role_packs
```

---

## 8. HTTPS interne

L'installation assistée configure HTTP et limite les ports au CIDR LAN. Le
mode IP peut activer un certificat auto-signé. Pour des noms DNS internes,
faites émettre les certificats par l'autorité interne de l'organisation et
configurez Nginx pour ces noms ; cette étape n'est pas automatisée par le
dépôt. Ne réouvrez pas les ports à toutes les adresses lors du provisionnement
TLS.

### 8.1 TLS sur IP et HSTS

Le déploiement type FinFlow est un **réseau interne (IP privée)**. L'installation automatique n'ouvre aucun port à Internet et n'utilise pas Let's Encrypt. HTTPS sur IP utilise un certificat auto-signé ou la PKI interne.

| Situation | Certificat | HSTS | Navigateur |
|-----------|------------|------|------------|
| **IP privée / LAN** | Auto-signé avec SAN `IP` ou PKI interne. | Désactivé avec le certificat auto-signé. | Avertissement navigateur ou confiance installée via la CA interne. |

Sur une instance interne déjà en HTTP :

```bash
sudo bash /opt/finflow/deploy/tls-ip/enable-ip-tls.sh /opt/finflow --self-signed
```

Le script refuse une IP publique et n'accepte que le mode auto-signé ; pour une confiance transparente, utilisez un certificat signé par la PKI interne.

Le script :

1. émet le certificat auto-signé sous `/etc/finflow/tls/current` ;
2. redirige HTTP:80 → HTTPS ;
3. termine le TLS aussi sur `:9000` (GED / URLs présignées) pour éviter le contenu mixte ;
4. pose `.finflow-tls-mode=selfsigned` et bascule Compose vers `docker-compose.ip-tls.yml` ;
5. aligne `.env` : `FRONTEND_BASE_URL=https://<IP>`, `DJANGO_SECURE_SSL_REDIRECT=True`, **HSTS à 0**.

Ne **pas** activer les valeurs Django du mode domaine (`SECURE_HSTS_SECONDS=31536000`, `INCLUDE_SUBDOMAINS`, `PRELOAD`) sur une IP interne.

Contrôle :

```bash
curl -k -fsSI https://<IP>/api/v1/health/
# Aucun en-tête Strict-Transport-Security (HSTS off)
```

---

## 9. Checklist post-installation

1. [ ] `http://finflow.intra` (ou l'URL LAN configurée) charge la SPA
2. [ ] `/api/v1/health/` depuis le LAN renvoie `ready: true`
3. [ ] Les routes API attendues sont accessibles depuis le LAN
4. [ ] Connexion admin + création d’une filiale
5. [ ] **Administration → Alertes e-mail** : SMTP filiale + test d’envoi
6. [ ] Génération d’un contrat / upload document → téléchargement OK (MinIO présigné)
7. [ ] `SMTP_SSL_VERIFY=1`
8. [ ] `FIELD_ENCRYPTION_KEY` présent dans `.env` (installateur ou ajout manuel)
9. [ ] `SEED_DEMO=0`
10. [ ] Mots de passe DB / MinIO / Django distincts et forts
11. [ ] Console MinIO `:9001` non exposée
12. [ ] Worker Celery up (`finflow ps`)
13. [ ] Sauvegardes planifiées (section 11)

---

## 10. Commandes d’exploitation courantes

### 10.1 Mise à jour assistée (recommandée)

Le contrôle final ouvre l’adresse `FRONTEND_BASE_URL` du fichier `.env`, identifie l’interface FinFlow et vérifie que l’API y répond avec `ready: true`. Une page Apache à la racine signale un problème de routage même lorsque l’application répond sur le port interne 8080. Pour une autorité HTTPS interne absente du magasin de confiance du serveur, indiquer son certificat avec `FINFLOW_PUBLIC_CA_FILE`.

```bash
sudo git clone https://github.com/Bouma-J/FinFlowV3.git /opt/finflow-update
sudo bash /opt/finflow-update/deploy/ubuntu-update.sh

# Contrôle sans toucher à la stack (Compose IP / TLS)
sudo bash /opt/finflow/deploy/ubuntu-update.sh --check /opt/finflow
```

Options utiles :

```bash
# Branche / répertoire personnalisés
GIT_BRANCH=main INSTALL_DIR=/opt/finflow sudo -E bash /opt/finflow/deploy/ubuntu-update.sh
```

Le script détecte automatiquement le mode **domaine** ou **IP** (`.finflow-deploy-mode`, `.finflow-tls-mode`, ou heuristique `.env`) via [`deploy/compose-files.sh`](../deploy/compose-files.sh). Il contrôle Docker Compose 2.24.4 ou supérieur. Le code neuf est récupéré dans `/opt/finflow-update`, puis copié vers l'installation. Le fichier `.env` n'est pas écrasé.

### 10.2 Exploitation courante

```bash
cd /opt/finflow
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
# Mode IP : ajouter  -f docker-compose.ip.yml

# État
$COMPOSE ps
$COMPOSE logs -f --tail=200 backend worker beat

# Shell Django
$COMPOSE exec backend python manage.py shell

# Redémarrage ciblé
$COMPOSE restart backend worker beat
```

Images **bakées** (pas de volume code) : tout changement Python/React exige `--build`.
Pour déployer un nouveau commit, utilisez exclusivement la copie `/opt/finflow-update` :
un `git pull` dans `/opt/finflow` échoue dès que l'installation a modifié des fichiers,
et un `up` manuel contourne le snapshot chiffré, les migrations contrôlées et les contrôles de santé.

### 10.3 Classement des pièces de crédit dans MinIO

Les nouveaux dépôts utilisent une racine par dossier, par exemple
`credits/FIL01/CR-2026-00001/`. Cette racine est attribuée en base et reste
stable lors d’un changement de libellé ou de référence. Une référence historique
ambiguë reçoit un suffixe qui distingue le dossier. Les pièces sont réparties
par rubrique, notamment `demande/`, `pieces-jointes/`, `analyse-financiere/`,
`visites/`, `contrats/generes/` et `contrats/signes/`. Les identifiants dans
les sous-rubriques distinguent les analyses, pièces et contrats homonymes.
Les originaux KYC et les pièces de sûretés partagées restent dans leurs registres.

La mise à jour prépare les répertoires en base. Pour reclasser les anciens fichiers,
utiliser le stockage configuré dans l’instance après déploiement. Prévoir l’espace
pour les copies et conserver une sauvegarde appariée de PostgreSQL et du bucket.
Depuis le répertoire de l’instance, remplacer `FIL01` par le code de la filiale.

```bash
cd /opt/finflow
read -r -a compose_files <<< "$(bash deploy/compose-files.sh "$PWD")"
docker compose "${compose_files[@]}" exec -T backend python manage.py migrate_credit_files --tenant FIL01
```

Après une simulation réussie, effectuer la copie puis contrôler les liens.

```bash
docker compose "${compose_files[@]}" exec -T backend python manage.py migrate_credit_files --tenant FIL01 --apply
docker compose "${compose_files[@]}" exec -T backend python manage.py migrate_credit_files --tenant FIL01
docker compose "${compose_files[@]}" exec -T backend python manage.py reconcile_credit_documents --tenant FIL01
```

La commande avec `--apply` copie les fichiers, relit leur contenu, compare
leurs empreintes et met à jour les liens dans une
transaction par dossier. Les clés d’origine sont conservées, notamment pour les
preuves figées lors de l’approbation. La deuxième simulation doit signaler zéro
lien à reclasser et se terminer sans erreur. Le dernier contrôle inventorie les
pièces crédit dont le lien GED manque. Pour les réindexer, relancer
`reconcile_credit_documents --tenant FIL01 --apply`, puis vérifier que son
inventaire est vide. Pour le reclassement des fichiers, ajouter
`--verbosity 2` pour obtenir les chemins détaillés. En cas de fichier manquant
ou de contenu divergent, traiter le dossier signalé puis relancer la commande.
Les autres dossiers déjà traités restent consultables.

Après la bascule, ouvrir dans FinFlow une pièce de crédit et son entrée GED,
un justificatif d’analyse et un contrat signé sur un même dossier. Vérifier
également un dossier ancien avec des versions conservées. Les politiques de
stockage définies sur le préfixe `documents/` doivent être revues pour les
pièces désormais sous `credits/` si la filiale utilise ces règles.

### 10.4 Destination des pièces jointes après déploiement

Dans **Administration → Intégrations → Stockage des pièces jointes**, l’administrateur Groupe
choisit le serveur ou le NAS pour les nouveaux dépôts de toutes les filiales.
La destination **Serveur** utilise le volume MinIO existant. Un changement de
destination conserve les pièces déjà déposées dans leur bucket d’origine, y
compris lorsque leur dossier de crédit reçoit ensuite d’autres pièces. Garder
les deux services et leurs adresses accessibles tant qu’ils contiennent des pièces.
Le **Centre de configuration** contient également un lien vers cet écran.

**Pour changer le disque ou le dossier du serveur**, ouvrir **Disque et dossier du serveur**.
L’écran indique le dossier actuel et l’espace libre sur les disques proposés.
Choisir le disque, saisir un dossier vide ou à créer, puis vérifier le chemin complet affiché.
Par exemple, sur un disque monté sur `/mnt/donnees`, la saisie de
`Pièces de crédit/Archives 2026` donne
`/mnt/donnees/finflow-documents/Pièces de crédit/Archives 2026`.
Confirmer l’interruption puis cliquer sur **Transférer les pièces du serveur**.
Le réglage s’applique à toutes les filiales. Le résultat reste consultable après reconnexion.

Prévoir une fenêtre de maintenance proportionnelle au volume à copier. Les
dépôts et les lectures du MinIO serveur sont suspendus pendant l’opération.
Le service copie également les métadonnées MinIO et compare les chemins, les
tailles et les empreintes SHA-256 avant d’activer la destination. Une erreur de
copie entraîne la remise en service de l’origine. Après validation de la copie,
la reprise s’effectue sur la destination pour préserver toute nouvelle écriture.
L’ancienne copie reste sur son disque. Après la bascule, relire une pièce
historique puis déposer et rouvrir une nouvelle pièce depuis le dossier et la GED.

Les scripts Ubuntu d’installation et de mise à jour installent le service hôte
et la découverte des disques. Pour un déploiement Compose géré manuellement sur
Ubuntu, exécuter une fois `sudo bash deploy/storage_agent/install.sh /opt/finflow`
puis recréer le backend avec la sélection Compose de l’instance (`sudo finflow up -d backend`
si la commande est installée). Le compte du service doit disposer d’une installation
protégée appartenant à root. Le backend reçoit la liste des disques et peut déposer
des demandes dans un répertoire dédié.

Les volumes locaux ext3, ext4, XFS et Btrfs montés en lecture-écriture sont pris
en charge. Le disque système propose `/srv/finflow-documents` lorsque `/srv`
est sur ce disque. Un disque de données monté sous `/mnt`, `/media`, `/srv`
ou sur `/data`, `/data1`, etc. propose son propre répertoire `finflow-documents`.
Les répertoires parents doivent appartenir à root et être protégés en écriture.
L’exploitant monte le disque dans Ubuntu et rend ce montage persistant au démarrage.
Les choix ultérieurs de disque et de dossier se font dans FinFlow, sans modifier
`.env`. Une ancienne valeur de `FINFLOW_SERVER_DATA_DIR` reste prise en compte
jusqu’au premier déplacement depuis l’écran.

**Si le NAS fournit déjà une API S3**, créer un bucket privé dédié et un compte
autorisant le dépôt, la lecture, le listage et la suppression dans ce bucket.
Dans le `.env` de l’instance, renseigner les deux adresses du **même** service.
L’adresse publique est celle que les navigateurs des agents peuvent joindre.
Exemple pour un service accessible en HTTPS sur le réseau interne :

```dotenv
FINFLOW_NAS_S3_ENDPOINT_URL=https://documents-nas.exemple.lan
FINFLOW_NAS_S3_PUBLIC_ENDPOINT_URL=https://documents-nas.exemple.lan
FINFLOW_NAS_S3_BUCKET_NAME=finflow-documents-nas
FINFLOW_NAS_S3_ACCESS_KEY_ID=<identifiant dédié>
FINFLOW_NAS_S3_SECRET_ACCESS_KEY=<secret>
```

**Si le NAS expose un disque iSCSI**, l’administrateur système présente à Ubuntu
un volume dédié, déjà formaté en XFS, avec connexion persistante au démarrage.
Ce disque doit appartenir exclusivement au service MinIO NAS de cette instance.
Renseigner en plus `FINFLOW_NAS_BLOCK_DEVICE=/dev/disk/by-id/…` dans le `.env`,
et utiliser `FINFLOW_NAS_S3_ENDPOINT_URL=http://minio-nas:9000`. La commande
`finflow` inclut alors `docker-compose.nas.yml`. Docker monte le disque NAS,
lance le second MinIO et initialise son bucket. En cas d’indisponibilité du
disque, le montage échoue. Pour ce mode, les identifiants du `.env` initialisent
le compte MinIO de ce service dédié.

Publier l’API du second MinIO via un nom HTTPS interne, par exemple
`https://documents-nas.exemple.lan`, vers `127.0.0.1:9010`. Le proxy doit
conserver l’en-tête `Host` avec le port éventuel (`proxy_set_header Host $http_host;`
pour Nginx), le chemin et la chaîne de requête des URL présignées. Garder le
service à la racine de son propre nom DNS. Le certificat doit être approuvé par
les postes utilisateurs. Si un proxy définit une politique de sécurité du
contenu, autoriser les deux origines documentaires dans `connect-src`.

Sur les deux MinIO, autoriser l’origine exacte de FinFlow pour les requêtes
CORS, y compris GET, HEAD et PUT. La configuration Docker fournie reprend
`DJANGO_CORS_ALLOWED_ORIGINS`. Pour un NAS S3 autonome, régler cette règle sur
le NAS. Conserver les buckets privés. Des règles CORS déjà définies sur un bucket
doivent également autoriser l’origine utilisée par les agents.

Après préparation de l’infrastructure, depuis le répertoire de l’instance :

```bash
# Uniquement pour le mode disque iSCSI
finflow up -d minio-nas minio-nas-init
finflow logs minio-nas-init

# Charger les nouvelles variables dans les processus applicatifs
finflow up -d backend worker beat
```

Dans l’écran de stockage, tester la destination puis enregistrer le choix.
Déposer une pièce de dossier sur chaque destination, rouvrir les deux depuis
FinFlow et depuis la GED, puis vérifier la destination active après rechargement.
Les sauvegardes d’instance incluent les deux buckets lorsque le NAS est configuré,
même après un retour des nouveaux dépôts vers le serveur. Le contrôle de
restauration compare tailles et empreintes séparément pour chaque bucket.

---

## 11. Sauvegardes

### Choisir le calendrier et la destination dans FinFlow

Lors de la première mise à jour qui ajoute cet écran, actualiser la copie Git
de déploiement avant de lancer son script. Cette version de l’outil installe
le minuteur Ubuntu chargé d’exécuter le calendrier. Pour une préproduction
installée dans `/opt/finflow` avec sa copie de déploiement sur `main` :

```bash
sudo git -C /opt/finflow-update pull --ff-only origin main
sudo bash /opt/finflow-update/deploy/ubuntu-update.sh /opt/finflow
```

Un administrateur Groupe ouvre **Administration → Supervision → Sauvegardes**.
Il choisit le disque ou le partage, indique éventuellement un sous-dossier,
puis utilise **Tester la destination**. Le serveur y écrit un fichier temporaire,
le relit et le supprime. Le NAS destiné aux archives peut être différent du
stockage MinIO utilisé par la GED.

Le disque système propose `/var/backups/finflow`. Pour proposer un autre
disque, un NAS ou un partage, l’exploitant le monte durablement en lecture-écriture
sous `/mnt`, `/media` ou `/srv` sur l’hôte Ubuntu. Les partages SMB/CIFS et
NFS sont reconnus. Par exemple, pour un partage monté sur `/mnt/nas-pra`,
l’écran propose `/mnt/nas-pra/finflow-sauvegardes`. Le compte utilisé pour le
montage doit pouvoir y créer, relire, renommer et supprimer des fichiers.
Les identifiants de montage restent dans la configuration du serveur. Une
destination déconnectée fait échouer la sauvegarde vers cette destination.

L’administrateur choisit un passage quotidien ou hebdomadaire, l’heure, le
fuseau horaire et la conservation en jours (1 à 3 650). Après enregistrement,
l’écran affiche la prochaine échéance et l’historique. **Sauvegarder maintenant**
utilise les réglages enregistrés. Après chaque succès, le service retire
les archives expirées produites par cette instance dans la destination et le
sous-dossier actifs. Les archives de l’emplacement précédent y restent après
un changement. Prévoir de l’espace sur le disque de travail local
(`/var/lib/finflow-backup-agent`) pour la capture, le chiffrement et le contrôle.

Le calendrier historique de 02 h 30 continue jusqu’au premier enregistrement
effectif dans l’écran. Ensuite, même en cas de désactivation explicite, seul
le calendrier enregistré pilote les sauvegardes automatiques. Le minuteur
systemd fonctionne quand le site Web est arrêté. En cas de reconstruction
du serveur, remonter la destination, récupérer la phrase de passe du coffre,
restaurer l’archive, puis enregistrer à nouveau le calendrier. Les archives
créées depuis l’écran contiennent une copie consultable des réglages dans
`backup-settings.json`.

Le [rapport de recette des restaurations sur disque local et partage SMB](../output/audits/Recette-restauration-sauvegardes.md)
présente les contrôles réalisés sur PostgreSQL, la GED et les contrats signés.

### Sauvegardes en ligne de commande et restauration

L’install pose un cron à 02 h 30 (`/etc/cron.d/finflow-backup`) et une phrase de
chiffrement dans `/root/.finflow-backup-pass` (mode 600). Chaque sauvegarde est
une archive GPG AES-256 (`.tar.gz.gpg`) contenant PostgreSQL, le miroir exact
des buckets documentaires MinIO configurés, le manifeste et le `.env` complet chiffré. Pendant la capture,
Nginx, le frontend, le backend, worker et beat sont mis en pause ; en mode IP
HTTP, le port MinIO est temporairement filtré. La fenêtre de maintenance dure
le temps du dump PostgreSQL, du miroir MinIO et de la copie du `.env`, puis les
services redémarrent avant le chiffrement et la rétention.

**Copiez la phrase de passe dans un coffre sécurisé indépendant du serveur.**
La phrase stockée uniquement dans `/root` ne survivrait pas à la perte du
serveur ; sans elle, les archives chiffrées sont irrécupérables. Testez
régulièrement une restauration `drill` sur une machine séparée.

```bash
# Snapshot manuel
sudo FINFLOW_DIR=/opt/finflow /opt/finflow/scripts/backup.sh

# Contrôle d'intégrité
sudo /opt/finflow/scripts/verify.sh /var/backups/finflow/snapshots/<stamp>.tar.gz.gpg

# Épreuve (stack jetable — ne touche pas la prod)
sudo /opt/finflow/scripts/restore.sh --target drill \
  --snapshot /var/backups/finflow/snapshots/<stamp>.tar.gz.gpg

# Sinistre (recrée la base, réécrit le bucket)
sudo /opt/finflow/scripts/restore.sh --target live \
  --snapshot /var/backups/finflow/snapshots/<stamp>.tar.gz.gpg \
  --confirm=RESTORE
# Ajouter --restore-secrets si la configuration complète du snapshot doit être restaurée.
```

La sauvegarde complète rapproche les références de la base des fichiers copiés sur le serveur et le NAS. Ce contrôle couvre la GED, y compris les versions sous rétention ou gelées, le KYC, les pièces de crédit et d’analyse, les visites, les garanties, les cautions, les contrats et le recouvrement. Il inclut les chemins conservés dans les avis et décisions de crédit. Une référence absente de sa destination ou une empreinte GED incorrecte interrompt la sauvegarde.

L’exercice de restauration relit les objets des buckets restaurés et compare leurs noms, tailles et empreintes avec l’archive. Il refait le rapprochement à partir de PostgreSQL restauré. Prévoir de l’espace temporaire pour cette copie de relecture. La restauration sur une instance utilise la base, le rôle PostgreSQL et les buckets définis sur la cible, même si leurs noms diffèrent de ceux de l’archive. Pour conserver ce paramétrage, lancer la restauration sans `--restore-secrets` et rétablir les clés applicatives nécessaires dans la configuration cible.

Après redémarrage, FinFlow relit une pièce référencée sur chaque destination qui en contient et vérifie son empreinte. Le contrôle de l’adresse `FRONTEND_BASE_URL` exige l’interface FinFlow et une réponse HTTP 200 de l’API avec `ready: true`. Avec une autorité de certification interne, indiquer le certificat de confiance dans `FINFLOW_PUBLIC_CA_FILE`.

Le script historique conserve 14 jours de sauvegardes quotidiennes, 8 copies
hebdomadaires et 12 copies mensuelles. Il accepte une copie hors site via
`BACKUP_OFFSITE_DIR=/mnt/backup-nas`. La
phrase de passe doit rester stockée séparément du répertoire de sauvegarde.

Ne jamais réinjecter un dump avec `psql` dans la base en service : le script
`restore.sh --target live` arrête l’application, recrée une base vide, puis
`pg_restore`.

Redis n’est pas dans le snapshot (files Celery / cache). Le versioning du
bucket MinIO reste recommandé en complément (`deploy/s3/lifecycle.json`).

Épreuve isolée (sans instance FinFlow) :

```bash
sudo bash /opt/finflow/deploy/backup/selftest.sh
```

---

## 12. Supervision minimale

| Contrôle | Commande / URL |
|----------|----------------|
| Santé API | `curl -fsS http://finflow.intra/api/v1/health/` |
| Conteneurs | `docker compose … ps` |
| Logs | `docker compose … logs -f backend worker` |
| Disque | `df -h` |
| Mémoire | `free -h` / `htop` |
| Certificat interne | vérifier le certificat déployé dans Nginx / PKI de l'organisation |

En prod avancée : brancher Prometheus / Grafana / Sentry (`SENTRY_DSN`) — voir [10 — Exploitation](10-exploitation-supervision.md).

---

## 13. Dépannage Ubuntu

| Symptôme | Piste |
|----------|--------|
| 502 Bad Gateway | Frontend/backend down ; `docker compose ps` + logs |
| Health `storage` KO | MinIO, credentials, `AWS_S3_*` |
| Fichiers AccessDenied | `AWS_S3_CUSTOM_DOMAIN` / protocole HTTPS / CORS bucket |
| E-mails en échec | SMTP filiale (UI), `SMTP_SSL_VERIFY=1`, logs worker |
| Alertes workflow absentes | Worker Celery up ; prefs « Alertes e-mail » |
| Accès LAN refusé | Vérifier le CIDR enregistré dans `/opt/finflow/.finflow-lan-cidr` et les règles UFW |
| Disque plein | Volumes Docker `docker system df` ; purger anciennes images |

```bash
docker system df
docker image prune -f
journalctl -u nginx -u docker -n 100 --no-pager
```

---

## 14. Récapitulatif des outils

| Catégorie | Outils |
|-----------|--------|
| OS | Ubuntu 22.04 / 24.04 / 26.04 LTS |
| Conteneurs | Docker Engine, Compose plugin, Buildx |
| Proxy / TLS | Nginx, OpenSSL, PKI interne éventuelle |
| Sécurité | UFW, Fail2ban |
| Stack applicative | PostgreSQL 16, Redis 7, MinIO, Gunicorn, Celery |
| Exploitation | git, curl, jq, htop, mc (MinIO client), cron |
| Documentation | `documentation/04-…`, `05-configuration.md`, ce guide |

---

## 15. Références

- **Dépôt GitHub :** [https://github.com/Bouma-J/FinFlowV3](https://github.com/Bouma-J/FinFlowV3)
- **Script d’install Ubuntu (noms DNS internes, filtrage LAN) :** [`../deploy/ubuntu-install.sh`](../deploy/ubuntu-install.sh)
- **Script d’install Ubuntu (IP, HTTP ou HTTPS) :** [`../deploy/ubuntu-install-ip.sh`](../deploy/ubuntu-install-ip.sh)
- **HTTPS sans domaine :** [`../deploy/tls-ip/enable-ip-tls.sh`](../deploy/tls-ip/enable-ip-tls.sh)
- **Script de mise à jour production :** [`../deploy/ubuntu-update.sh`](../deploy/ubuntu-update.sh)
- **Compose surcharge IP :** [`../docker-compose.ip.yml`](../docker-compose.ip.yml), [`../docker-compose.ip-tls.yml`](../docker-compose.ip-tls.yml)
- Configuration détaillée : [05 — Configuration](05-configuration.md)
- Architecture : [02 — Architecture technique](02-architecture-technique.md)
- Exploitation : [10 — Exploitation](10-exploitation-supervision.md)
- Kubernetes (alternative) : [`../deploy/k8s/README.md`](../deploy/k8s/README.md)
- Variables d’exemple : [`.env.example`](../.env.example), [`backend/.env.example`](../backend/.env.example)

---

*FIN_FLOW — Thuin Tech — Déploiement Ubuntu.*
