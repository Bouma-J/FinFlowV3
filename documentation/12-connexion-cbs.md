# 12 — Connexion au Core Banking (CBS)

Guide complet pour **configurer**, **tester** et **étendre** l’intégration FIN_FLOW ↔ Core Banking System d’une filiale.

> Chaque filiale possède son propre CBS. FIN_FLOW n’embarque pas la comptabilité : il instruit, décide, journalise, puis s’appuie sur un **connecteur paramétrable par tenant**.

---

## 1. Principes

| Règle | Détail |
|-------|--------|
| 1 connecteur actif / filiale | Les opérations CBS utilisent l’unique connecteur actif. Si aucun ou plusieurs connecteurs sont actifs, le routage est suspendu. |
| Isolation | Le connecteur est `TenantScoped` : une filiale ne voit / n’utilise que le sien |
| Orchestration commune | Idempotence, journal `IntegrationLog`, retries — indépendants du protocole |
| Adaptateur | `get_adapter(connector)` choisit `SimulatedAdapter` en mode `LOCAL` et `RestAdapter` en mode `CBS` (protocole REST configuré) |
| Blocage métier | Mains levées / dations interrogent le CBS ; échec → processus **bloqué** (`CoreBankingError`) |

Code de référence :
- Modèles : `backend/apps/corebanking/models.py`
- Services : `backend/apps/corebanking/services.py`
- API : `/api/v1/cbs-connectors/`, `/api/v1/integration-logs/`
- UI : **Administration → Connecteurs CBS** (`/admin/connecteurs`)

---

## 2. Prérequis métier côté FIN_FLOW

Avant d’appeler le CBS, renseigner les **références croisées** :

| Objet | Champ | Usage |
|-------|-------|--------|
| Client | `cbs_client_id` | Matricule client CBS (dation, encours, mise en place `codeAdherent`) |
| Client | `cbs_account_number` | Compte / `numManuel` pour mise en place |
| Agence | `cbs_point_of_service_id` | `idPointService` Perfect |
| Produit de crédit | `cbs_product_code`, saisi manuellement dans **Administration → Catalogue → Produits** | `idProduitCrd` |
| Utilisateur | `cbs_id` (sinon `employee_id`) | `idGestionnaire` |
| Périodicité | `LoanPeriodicity.cbs_code` | `idPeriodicite` |
| Méthode remboursement | `RepaymentMethod.cbs_code` | `idProduitRemb` |
| Devise | `Currency.cbs_code` (= code Perfect, ex. `FCFA`) | `codeDevise` |
| Prêt / dossier | `core_banking_reference` (loan) | Réf. prêt CBS (solde, main levée) |
| Prêt | `cbs_*` (demande, contrat, statut) | Références renvoyées par `crd/simple` |
| Main levée | `cbs_loan_reference` | Réf. prêt contrôlée au CBS |
| Dation | `cbs_client_id` | Encours total client au CBS |

UI : **Administration → Référentiels CBS** (`/admin/referentiels-cbs`).

Sans matricule / référence prêt, les contrôles CBS lèvent une erreur explicite.

---

## 3. Configurer un connecteur (UI)

1. Se connecter avec un profil **admin filiale** (ou Groupe + filiale sélectionnée).
2. Menu **Administration → Connecteurs CBS**.
3. Créer un connecteur :

| Champ UI | Description |
|----------|-------------|
| Nom | Ex. `CBS Filiale Abidjan` (unique par filiale) |
| Protocole | `REST`, `SOAP`, `SFTP`, `BATCH` |
| URL de base | Endpoint racine du CBS (ou hôte SFTP) |
| Timeout (s) | Défaut `30` |
| Tentatives max | Défaut `3` (échecs → `RETRY` puis `FAILED`) |
| Auth username / password | Stockés dans `auth_config` (write-only côté API) |
| Création des clients | Recherche par code CBS ou saisie manuelle, ou saisie manuelle uniquement |
| Mode de décaissement | Enregistrement du prêt dans FinFlow uniquement, ou transmission au CBS. Ce choix est indépendant de la création des clients. |
| Simulation prêt soldé | Pilotage démo `mapping_rules.simulate` |
| Simulation encours client | Montant défaut pour `GET_CLIENT_OUTSTANDING` |

4. Pour changer de destination, préparez le nouveau connecteur inactif. Vérifiez le journal des transmissions de crédit en cours, désactivez l’ancien connecteur puis activez le nouveau. Actualisez les contrôles et l’autorisation du dossier avant un nouvel envoi.
5. Si une filiale possède déjà plusieurs connecteurs actifs, tous restent visibles. Désactivez ceux qui ne doivent plus servir. La recherche de client par code et les transmissions reprennent lorsqu’un seul connecteur actif est configuré. La création manuelle d’un client reste accessible pendant la correction.

Le seed explicite de démonstration (`SEED_DEMO=1`) prépare `CBS Filiale 01` avec une URL fictive. En présence d’un routage personnalisé, le profil de démonstration est créé inactif. Le bootstrap post-déploiement conserve les connecteurs et les modes choisis par la filiale.

---

## 4. Configurer via API

### 4.1 Création

```http
POST /api/v1/cbs-connectors/
Authorization: Bearer <access>
X-Tenant-Id: <uuid-filiale>   # obligatoire si utilisateur Groupe
Content-Type: application/json

{
  "name": "CBS Production",
  "protocol": "REST",
  "base_url": "https://cbs.filiale.example/api/v1",
  "timeout_seconds": 30,
  "max_retries": 3,
  "is_active": true,
  "certificate_reference": "vault:cbs-fil01-mtls",
  "auth_config": {
    "username": "VOTRE_USER",
    "password": "VOTRE_PASS",
    "scope": "perfect"
  },
  "mapping_rules": {
    "endpoints": {
      "authentification": "gateway-perfect/authentification",
      "adh_situation": "gateway-perfect/adh/situation",
      "crd_simple": "gateway-perfect/crd/simple",
      "ref_devise_list": "gateway-perfect/ref/devise-list",
      "ref_object_fin_list": "gateway-perfect/ref/object-fin-list",
      "ref_source_fin_list": "gateway-perfect/ref/source-fin-list",
      "ref_motif_decision_list": "gateway-perfect/ref/motif-decision-list",
      "ref_profession_list": "gateway-perfect/ref/profession-list",
      "ref_gestionnaire_list": "gateway-perfect/ref/gestionnaire-list"
    },
    "simulate": {
      "loan_settled_default": true,
      "loan_outstanding_default": "100000",
      "loan_unsettled_refs": ["UNSOLDE-DEMO"],
      "client_outstanding_default": "1000000",
      "client_outstanding_by_id": {
        "CLI-CBS-001": "2500000"
      }
    },
    "field_map": {
      "loan_ref": "numeroPret",
      "cbs_client_id": "matriculeClient"
    }
  }
}
```

Notes :
- `auth_config` est **write-only** (jamais renvoyé en lecture API).
- Authentification Perfect : `POST {base_url}/gateway-perfect/authentification` en `application/x-www-form-urlencoded` (`username`, `password`, `scope=perfect`) → `accessToken`, puis `Authorization: Bearer …` sur les autres appels.
- Jeton statique optionnel : `auth_config.access_token` (bypass de `/authentification`).
- Référentiels Perfect (GET + Bearer) : `ref/devise-list`, `ref/periodicite-list`,
  `ref/object-fin-list`, `ref/source-fin-list`, `ref/motif-decision-list`,
  `ref/profession-list`, `ref/point-service-list`, `ref/gestionnaire-list`
  (+ `type-piece-identite-list` déclaré).
  Réponses `{ datas: [{ id, code, libelle }] }`.
  **Source unique** : pas de CRUD manuel sur devises / périodicités / objets /
  sources / motifs / professions / points de service / gestionnaires.
  Import : `POST /api/v1/cbs-connectors/{id}/sync-referentials/`
  (UI **Référentiels CBS → Mettre à jour depuis le CBS**).
  Association manuelle : agence ↔ point de service, utilisateur ↔ gestionnaire
  (listes déroulantes sur les IDs syncés).
- `mapping_rules` est libre (JSON) : simulation, mapping de champs, codes produit CBS, etc.
- `certificate_reference` : pointeur vers un certificat (coffre / volume monté), pas le certificat lui-même.

### 4.2 Liste / activation

```http
GET  /api/v1/cbs-connectors/?is_active=true
PATCH /api/v1/cbs-connectors/{id}/
{"is_active": false}
```

### 4.3 Test de connexion (PING)

```http
POST /api/v1/cbs-connectors/{id}/test_operation/
Content-Type: application/json

{
  "operation": "PING",
  "payload": {}
}
```

Réponse = objet `IntegrationLog` (`status`, `response_payload`, `external_reference`, …).

Autres opérations de test utiles :

```json
{
  "operation": "GET_LOAN_STATUS",
  "payload": { "loan_ref": "PRET-123", "currency": "XAF" }
}
```

```json
{
  "operation": "GET_CLIENT_OUTSTANDING",
  "payload": { "cbs_client_id": "CLI-CBS-001", "currency": "XAF" }
}
```

---

## 5. Catalogue des opérations normalisées

FIN_FLOW parle au CBS via un **contrat métier interne**. L’adaptateur traduit vers l’API réelle de la filiale.

| Code opération | Payload attendu | Réponse normalisée (succès) | Consommateurs |
|----------------|-----------------|-----------------------------|---------------|
| `PING` | `{}` | `{ status: "ACK", external_reference }` | Test connecteur |
| `GET_LOAN_STATUS` | `{ loan_ref, currency? }` | `{ settled, outstanding, currency, raw, external_reference }` | Main levée, contrôle solde |
| `GET_CLIENT_OUTSTANDING` | `{ cbs_client_id, currency? }` | `{ total_outstanding, currency, breakdown[], raw, … }` | Dation (preview + initiation) |
| `GET_CLIENT_SITUATION` | `{ codeAdherent? / numManuel? / numPieceIdentite? }` | `{ raw, … }` (situation adhérent Perfect) | Import client CBS |
| `SUBMIT_CREDIT` | corps Perfect `crd/simple` | `{ num_demande, ref_demande, num_contrat, limit_credit, montant, raw, … }` | Mise en place dossier |

Constantes : `OP_*` dans `services.py`.

### 5.1 Mise en place — `SUBMIT_CREDIT` (Perfect `POST …/crd/simple`)

Lorsque la filiale choisit **Transmettre le décaissement au CBS**, l’agent habilité transmet le dossier après le contrôle final et l’autorisation. FinFlow crée le prêt et son échéancier après la réponse positive du CBS.

| Élément | Détail |
|---------|--------|
| Endpoint | `POST {base_url}/{mapping_rules.endpoints.crd_simple}` (défaut `gateway-perfect/crd/simple`) |
| Auth | `Authorization: Bearer {accessToken}` — jeton via `POST …/authentification` (username/password/scope=perfect) ou `auth_config.access_token` |
| Orchestration | `apps.corebanking.disbursement.submit_credit_to_cbs` |
| Idempotence | `disburse:{application_id}` |
| Callback | `POST /api/v1/cbs/callbacks/crd/{application_id}/` |

**Mapping dossier → payload**

| Champ Perfect | Source FIN_FLOW |
|---------------|-----------------|
| `externalId` | `application.reference` |
| `callbackUrl` | `{PUBLIC_API_BASE_URL}/api/v1/cbs/callbacks/crd/{id}/` |
| `idPointService` | `agency.cbs_point_of_service_id` ou `mapping_rules.disbursement.defaults` |
| `codeAdherent` / `numManuel` / `numPieceIdentite` | `client.cbs_client_id` / `cbs_account_number` / `national_id` (au moins un) |
| `idPeriodicite` | `MONTHLY` → `MENSUEL`, etc. |
| `taux` | taux dossier / produit |
| `nombreEcheance` | Nombre de périodes contractuelles. Pour un paiement unique au terme (`BULLET`), la filiale doit d’abord confirmer en recette que Perfect utilise ce champ pour déterminer la durée et interprète le mécanisme comme un seul paiement. |
| `idObjetFinancement` | `purpose_type` mappé (ex. `CONSUMPTION` → `CONSOMMATION`) |
| `idGestionnaire` | `mapping_rules.disbursement.defaults.idGestionnaire` |
| `idProduitCrd` | `product.cbs_product_code`, saisi manuellement dans le produit local (aucun endpoint de catalogue produit crédit n’est disponible dans le CBS testé) |
| `idProduitRemb` | `RepaymentMethod.cbs_code` du mécanisme choisi dans le dossier (mapping à revoir séparément) |
| `montantDemande` | montant de référence (accordé) |
| `codeDevise` | devise dossier |

Le réglage **Mode de décaissement** se trouve dans **Administration → Connecteurs CBS**. Sa valeur est conservée dans `mapping_rules.disbursement.execution_mode`.

| Choix | Effet sur le dossier autorisé |
|---|---|
| `LOCAL` | L’agent enregistre le prêt et l’échéancier dans FinFlow. Cette action ne transfère pas de fonds et ne crée aucune référence CBS. |
| `CBS` | FinFlow envoie le dossier au CBS par REST. Un refus ou une indisponibilité bloque la création du prêt. |
| Réglage historique | En l’absence de choix explicite, le connecteur conserve son fonctionnement antérieur. La simulation reste réservée aux environnements de démonstration et de test. |

Références CBS stockées sur `Loan` : `cbs_external_id`, `cbs_demande_number`, `cbs_demande_ref`, `cbs_contract_number`, `cbs_disbursement_status`, `core_banking_reference`.

Exemple `mapping_rules` (défauts Perfect — `perfect_defaults.py`) :

```json
{
  "provider": "perfect",
  "force_simulate": false,
  "endpoints": {
    "authentification": "gateway-perfect/authentification",
    "adh_situation": "gateway-perfect/adh/situation",
    "crd_simple": "gateway-perfect/crd/simple"
  },
  "disbursement": {
    "mode": "CBS",
    "execution_mode": "CBS",
    "callback_secret": "optionnel",
    "defaults": {
      "idPointService": "PS01",
      "idGestionnaire": "GEST01",
      "idProduitRemb": "COMPTE-COURANT"
    },
    "periodicity_map": {
      "BIMONTHLY": "BIMENSUEL",
      "MONTHLY": "MENSUEL"
    },
    "purpose_map": {
      "CONSUMPTION": "CONSOMMATION",
      "EQUIPMENT": "EQUIPEMENT"
    }
  }
}
```

Chaque nouvelle filiale reçoit automatiquement ce connecteur via `bootstrap_tenant` → `ensure_perfect_connector` (idempotent). Renseigner ensuite `base_url`, `auth_config.username` / `password`.

Variable d’environnement : `PUBLIC_API_BASE_URL` (URL publique de l’API pour le callback Perfect).

### Extension du catalogue (suite)

Opérations encore à brancher selon besoins filiale :
- `CREATE_CLIENT` / `UPDATE_CLIENT`
- `GET_SCHEDULE`

---

## 6. Mode simulation (démo / UAT sans CBS réel)

Si `mapping_rules.force_simulate` est vrai, ou si l’URL est vide, `get_adapter()` renvoie `SimulatedAdapter` (**aucun appel réseau**). Le comportement se pilote via `mapping_rules.simulate` :

| Clé | Effet |
|-----|--------|
| `loan_settled_default` | `true`/`false` — solde par défaut |
| `loan_outstanding_default` | Encours si non soldé |
| `loan_unsettled_refs` | Liste de refs toujours non soldées |
| Préfixe `UNSOLDE-` / `UNSETTLED-` | Convention recette : ref prêt forcée « ouverte » |
| `client_outstanding_default` | Encours client par défaut |
| `client_outstanding_by_id` | Override par matricule |
| `credit_submit_fail` | Simule un refus de mise en place |
| `credit_fail_external_ids` | Liste d’`externalId` refusés |

Exemple recette main levée **refusée** : utiliser une référence prêt `UNSOLDE-TEST-01`.

---

## 7. Brancher un CBS réel (REST Perfect)

`get_adapter()` sélectionne déjà `RestAdapter` lorsque `protocol=REST`, `base_url` est renseignée et `force_simulate` est faux.

Opérations REST implémentées :
- `GET_CLIENT_SITUATION` → `adh/situation`
- `SUBMIT_CREDIT` → `crd/simple`
- `GET_LOAN_STATUS` → `crd/situation` (échéancier → soldé / encours pour main levée)

### 7.1 Contrat d’un adaptateur

Sous-classer `BaseAdapter` et implémenter :

```python
def send(self, operation: str, payload: dict) -> dict:
    # 1. Lire self.connector.base_url, auth_config, mapping_rules, timeout
    # 2. Traduire operation + payload → requête CBS native
    # 3. Retourner un dict NORMALISÉ (voir §5)
    # 4. En cas d'erreur transport / 5xx : lever une Exception
    #    → send_operation marque RETRY ou FAILED
```

### 7.2 Checklist REST typique

1. Authentification Perfect : `username` / `password` / `scope=perfect` →
   `POST {base_url}/gateway-perfect/authentification` (form-urlencoded) →
   `accessToken` dans `Authorization: Bearer …`.
2. mTLS si exigé (`certificate_reference` + montage secret K8s).
3. Timeouts = `connector.timeout_seconds`.
4. Renseigner codes produit / point de service / gestionnaire (UI admin + `mapping_rules`).
5. Exposer `PUBLIC_API_BASE_URL` pour les callbacks Perfect.
6. Ne jamais logger `password` / Bearer en clair.
7. Tests unitaires + `test_operation` PING / SUBMIT_CREDIT sur l’environnement de recette.

### 7.3 SOAP / SFTP / BATCH

| Protocole | Approche suggérée |
|-----------|-------------------|
| SOAP | Client zeep / suds ; WSDL dans `mapping_rules` ; opérations = méthodes |
| SFTP | Déposer / lire fichiers nominatifs ; Celery pour polling ; ACK via fichier retour |
| BATCH | Export périodique + import statuts ; réconciliation via `IntegrationLog` |

Le journal et l’idempotence restent identiques quelle que soit la transport.

---

## 8. Flux métier qui interrogent le CBS

```
┌─────────────────┐     resolve_active_connector
│ Processus métier│ ──────────────────────────► Connecteur filiale
│ (garanties…)    │                                     │
└────────┬────────┘                                     ▼
         │                                    get_adapter().send()
         │  get_loan_status /                           │
         │  get_client_outstanding                      ▼
         │                                    IntegrationLog (journal)
         ▼
   Blocage si échec / non soldé / encours insuffisant
```

| Processus | Service CBS | Règle |
|-----------|-------------|-------|
| Initiation **main levée** | `assert_loan_settled` | Prêt **doit être soldé** |
| Consultation crédits client (UI ML) | `get_loan_status` | Affiche `cbs_settled` / encours |
| Preview **dation** | `preview_dation_cbs` → `get_client_outstanding` | Affiche créance CBS |
| Initiation **dation** | `assert_client_outstanding_for_dation` | Encours **> 0** (seuil paramétrable) |
| Retry ML / dation bloquée | Actions `retry_cbs` | Relance le contrôle |
| **Mise en place** dossier | `submit_credit_to_cbs` → `SUBMIT_CREDIT` / `crd/simple` | Succès CBS requis (sauf `skip_cbs`) |

Fichier métier garanties : `backend/apps/guarantees/process_services.py`.  
Mise en place : `backend/apps/corebanking/disbursement.py` + `disburse_application`.

**Mise en place** : FIN_FLOW pousse la demande Perfect, puis enregistre le prêt local au **montant accordé** ; les frais sont affichés dans FIN_FLOW mais **prélevés par le CBS**.

---

## 9. Journalisation, idempotence et rejeux

### 9.1 IntegrationLog

Chaque appel crée un log :

| Statut | Signification |
|--------|----------------|
| `PENDING` | En cours |
| `SUCCESS` | ACK reçu |
| `RETRY` | Échec, `attempts < max_retries` |
| `FAILED` | Échec définitif |

Consultation :
- API `GET /api/v1/integration-logs/?status=RETRY`
- Admin Django → Journaux d’intégration

### 9.2 Idempotence

```python
send_operation(connector, operation, payload, idempotency_key="disburse:UUID")
```

Si une clé a déjà un log `SUCCESS` pour ce connecteur → **pas de nouvel envoi** (anti doubla mise en place).

Contrainte DB : unicité `(connector, idempotency_key)` lorsque la clé est non vide.

### 9.3 Rejeu automatique

Celery Beat : toutes les **10 minutes** :

```
retry-cbs-integrations → apps.corebanking.tasks.retry_cbs_integrations
```

Rejoue les logs `RETRY` (limite configurable).

Rejeu manuel :

```http
POST /api/v1/integration-logs/{id}/retry/
```

(uniquement si statut `FAILED` ou `RETRY`).

---

## 10. Procédure de mise en service filiale

1. **Recette** : créer un connecteur, laisser `SimulatedAdapter`, valider UI mains levées / dations.
2. **CBS test** : configurer `RestAdapter` avec `base_url` pointant vers l’environnement de test.
3. `POST …/test_operation/` avec `PING`, puis `GET_LOAN_STATUS` / `GET_CLIENT_OUTSTANDING` sur des comptes connus.
4. Renseigner `cbs_client_id` / refs prêt sur un client et un dossier pilote.
5. Parcourir main levée (prêt soldé) et dation (encours > 0) de bout en bout.
6. Vérifier les `IntegrationLog` (SUCCESS) et l’absence de secrets dans les logs applicatifs.
7. **Production** : secrets via vault / variables K8s, `is_active=true` sur le connecteur prod uniquement, monitoring des `RETRY`/`FAILED`.

---

## 11. Dépannage

| Symptôme | Cause probable | Action |
|----------|----------------|--------|
| « Aucun connecteur Core Banking actif » | Pas de connecteur ou tous inactifs | Créer / activer dans Connecteurs CBS |
| « Référence prêt CBS manquante » | `cbs_loan_reference` / `core_banking_reference` vide | Compléter la fiche prêt / formulaire ML |
| « Matricule … manquant » | `cbs_client_id` vide sur le client | Mettre à jour la fiche client |
| Main levée refusée (encours) | Prêt non soldé au CBS (ou sim `UNSOLDE-`) | Vérifier CBS / simulation |
| Dation refusée | Encours CBS ≤ 0 | Vérifier matricule / `client_outstanding_*` |
| Logs en `RETRY` | Exception adaptateur / timeout | Logs `finflow`, augmenter timeout, corriger auth |
| Double envoi évité | Idempotency key déjà SUCCESS | Comportement normal |

```bash
docker compose logs -f backend worker beat | findstr /i "Core Banking CBS"
```

---

## 12. Sécurité

- Stocker mots de passe / secrets CBS hors dépôt Git (`auth_config` en base + chiffrement disque / vault).
- Restreindre les permissions de création de connecteurs aux admins filiale.
- Réseau : autoriser uniquement les IP FIN_FLOW vers le CBS (firewall).
- Ne pas exposer `auth_config` dans les exports / Swagger responses (déjà write-only).
- Auditer les changements de connecteur via piste d’audit tenant.

---

## 13. Références croisées

- Cahier des charges §3.7 — Mise en place et intégration Core Banking : [`../charge.txt`](../charge.txt)
- API générale : [`06-api-et-integrations.md`](06-api-et-integrations.md)
- Admin / sécurité : [`08-administration-securite.md`](08-administration-securite.md)
- Exploitation (Celery retry) : [`10-exploitation-supervision.md`](10-exploitation-supervision.md)
- Glossaire : [`11-glossaire.md`](11-glossaire.md)

### Situations utilisées en dation, passage en perte et suivi des promesses

La dation interroge la situation adhérent réelle à l’ouverture, à la soumission et à la clôture. Le connecteur attend le `codeAdherent` demandé, la date de situation du jour (`dateSituation` ou `as_of`, au format AAAA-MM-JJ), la devise du dossier (`currency`, `devise` ou `codeDevise` au format ISO) et l’encours agrégé explicite (`encoursTotalClient` ou `total_outstanding`). Si la passerelle de la filiale fournit uniquement le plafond du client, la dation reste bloquée jusqu’à ce que l’intégration fournisse une situation complète.

Le passage en perte est intégral. Pour un crédit suivi dans le CBS, la ligne de `crd/situation` doit porter la référence du prêt, la devise et la date de situation du jour, ainsi que le capital restant dû (`capitalRestantDu`, `capital_restant_du` ou `outstanding_principal`). Le prêt local sans référence CBS utilise le dernier arrêté rapproché du jour avec sa pièce vérifiée. Les opérations proposent le montant et le décideur le revérifie. Toute différence de capital requiert une nouvelle demande. Une demande historique sans preuve d’encours doit être remplacée. La décision FinFlow conserve les deux observations. L’écriture comptable CBS reste une opération distincte.

Pour imputer les paiements bancaires aux promesses, `crd/situation` peut fournir une liste `reglementsConfirmes`. Chaque mouvement comporte `reference`, `refDemande`, `devise` (ISO), `montant`, `dateValeur` (AAAA-MM-JJ) et `statut` égal à `CONFIRME`. Vérifier en recette avec la filiale que la passerelle transmet ces champs. Le rapprochement local utilise les mouvements documentés de l’arrêté. Un mouvement s’impute une seule fois, en priorité sur la promesse éligible la plus proche de son échéance. Un versement intervenu après la date promise n’atteste pas son respect à cette date. L’écran distingue montant promis, imputé et restant. Une promesse échue dont le paiement reste à établir est signalée « À vérifier ».
Pour la reprise de l’historique, la commande `python manage.py audit_collection_evidence --tenant CODE_FILIALE --details` répertorie les dations dont le dernier encours sauvegardé est simulé, les pertes sans justificatif d’arrêté et les promesses anciennement déclarées tenues sans imputation documentée. Elle laisse les données intactes. Avant toute régularisation comptable, vérifier les références sur les relevés de la banque et les décisions signées.


### Reprise du portefeuille et justification des flux

Le journal de reprise dans les paramètres du connecteur présente chaque lot, ligne, référence et motif de rapprochement. Un fichier accepte jusqu’à 5 000 références. Les doublons restent identifiables. La reprise exige le client et l’agence exacts, le produit dans sa devise, les termes d’origine et un échéancier bancaire complet. Le capital restant dû, le retard et le capital initial représentent des montants distincts. Corriger la correspondance ou la source puis soumettre de nouveau la référence. Une reprise aboutie relie les anciens rejets du même connecteur à son lot. Les différences sur le contrat déjà enregistré demandent une revue opérationnelle du prêt. Les nouveaux crédits produits et les prêts historiques repris sont distingués dans les indicateurs.

Pour une mise en place CBS, FinFlow conserve le capital, le net à recevoir, les frais et les échéances autorisées. La comptabilisation automatique attend la confirmation du versement, sa référence, sa date de valeur, sa devise, son capital, son net, ses frais et chaque ligne d’échéance. Les noms des champs de preuve complémentaires acceptés à la réception incluent `montantNetVerse`, `totalFraisPreleves` et `datas`. La filiale doit qualifier ce que sa passerelle renvoie réellement. Un retour incomplet demande le rapprochement du mouvement sur une pièce GED vérifiée. Le décideur renseigne les montants constatés et vérifie les échéances de la pièce avant validation.

### Inventaire des dossiers à reprendre après migration

En mode local, la mise en place continue dès son autorisation. La liste **Prêts** affiche séparément **Versement initial à rapprocher**. Un comptable habilité, distinct de l’exécutant du dossier, constate le net versé et les frais prélevés dans la devise du prêt. Il saisit la référence précise du mouvement de caisse ou de banque, la référence de ligne du grand livre et la date de valeur. Les pièces du mouvement et du grand livre doivent avoir été vérifiées indépendamment et rester consultables dans la GED du dossier. Une même écriture ou un même mouvement ne peut justifier deux prêts. Pour un prêt historique dont les frais autorisés sont inconnus, joindre en plus les conditions signées classées comme offre de crédit. L’exécutant d’origine doit être identifiable.

L’indicateur **Versements locaux à rapprocher** donne le nombre de prêts et leur capital brut par devise. Le filtre des prêts utilise `/api/v1/loans/?local_funding=pending` pour les dossiers en attente et `local_funding=reconciled` pour ceux déjà contrôlés. Le dossier PDF indique le résultat du rapprochement. Ce suivi lit des preuves du mouvement déjà passé dans la caisse, la banque et le grand livre. Il ne produit aucune nouvelle écriture dans ces systèmes.

Sur une copie récente de la base ou avec un compte PostgreSQL de lecture, depuis le répertoire backend, exécuter `python manage.py audit_credit_history --tenant CODE --details`. Le filtre facultatif `--currency EUR` sélectionne une devise. Sans `--tenant`, la commande couvre toutes les filiales. La sortie JSON par ligne comprend les comptages par type de contrôle et devise, puis le total de signalements pour la filiale. L’option `--details` ajoute les UUID techniques du dossier et de l’objet à rapprocher. Les montants, références métier, noms, coordonnées et justificatifs restent dans le dossier. Plusieurs signalements peuvent concerner un même dossier.

Le relevé couvre le service externe absent, sans preuve ou non rapproché, la devise d’expertise, les devises et observations simulées des dations, les plafonds CBS des clients liés à un dossier, les prêts repris sans ligne rapprochée ou sans échéancier équilibré, les constats de décaissement, les impayés sans observation, les preuves du capital et des écritures de pertes ou de restructurations ainsi que la version et la devise des arrêtés locaux. Les totaux utilisent la devise du dossier, ou celle de la créance pour les lignes de dation. « INCONNUE » signale une unité indisponible. Chaque ligne appelle un rapprochement humain. Une ancienne valeur plausible ne prouve pas sa provenance, et une observation conservée ne prouve pas à elle seule que sa devise est correcte. Pour lever les écarts, examiner les pièces et le relevé source dans leur circuit métier. Le rapport analyse les données enregistrées à l’instant du relevé, sans interroger la banque ni rouvrir les fichiers et sans réécrire une décision.
