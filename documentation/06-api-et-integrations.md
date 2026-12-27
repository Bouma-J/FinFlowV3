# 06 — API et intégrations

## 1. Bases

| Élément | Valeur |
|---------|--------|
| Préfixe REST | `/api/v1/` |
| Schéma OpenAPI | `/api/schema/` |
| Swagger UI | `/api/docs/` |
| Format | JSON (multipart pour fichiers) |
| Auth | `Authorization: Bearer <access_token>` |
| Filiale (Groupe) | `X-Tenant-Id: <uuid>` |

Pagination DRF : `count`, `next`, `previous`, `results` (page size 25, max 200).

## 2. Authentification

```http
POST /api/v1/auth/token/
{"username":"group_admin","password":"…","otp":"123456"}
```

Une connexion réussie renvoie `access`, `refresh` et `must_change_password`. Pour un compte déjà équipé d’une application, l’absence de code donne `401` avec `mfa_required`. Un code incorrect donne `mfa_invalid`.

Lorsqu’une application doit être associée, les identifiants valides donnent une réponse `200` avec `code: mfa_enrollment_required`, `secret` et `provisioning_uri`. Pour un compte devant confirmer un code par e-mail, la réponse est `200` avec `code: mfa_email_required`, l’adresse masquée `destination` et les délais `expires_in` et `resend_after` en secondes. Dans les deux cas, le client renvoie les identifiants et le champ `otp` au même endpoint pour obtenir la session. Il doit vérifier la présence de la paire de jetons avant d’ouvrir la session. Après le délai de renvoi, il peut demander un nouveau code par e-mail en soumettant à nouveau les identifiants seuls.

| Endpoint | Description |
|----------|-------------|
| `POST /auth/token/` | Login |
| `POST /auth/token/refresh/` | Nouveau access (+ refresh rotaté) |
| `POST /auth/logout/` | Ferme la session courante et invalide son jeton de renouvellement |
| `POST /auth/session/activity/` | Signale une interaction de l’utilisateur. Renvoie le délai `idle_timeout_minutes`, l’échéance `idle_expires_at` et la durée restante `idle_remaining_ms` |
| `POST /auth/session/lock/` | Ferme la session identifiée par le jeton courant |
| `POST /auth/mfa/setup/` | Prépare la clé de l’application ou envoie le code d’activation par e-mail selon la méthode du compte |
| `POST /auth/mfa/confirm/` | Confirme l’activation volontaire avec le code et renvoie la nouvelle paire de jetons |
| `POST /auth/mfa/disable/` | Pour l’e-mail, un premier appel avec le mot de passe envoie un code dédié. Le mot de passe et le code de la méthode active confirment la désactivation facultative et renouvellent les jetons |

Le profil courant (`GET /users/me/`) expose la méthode `mfa_method` (`TOTP` ou `EMAIL`), l’obligation `mfa_required` et l’activation `mfa_enabled`. L’administrateur choisit la méthode et l’obligation. Le titulaire confirme l’activation avec un code.

## 3. Ressources principales (routers)

Liste non exhaustive — le détail des champs est dans Swagger.

| Préfixe | Module |
|---------|--------|
| `/tenants/`, `/agencies/` | Organisation |
| `/users/`, `/roles/`, `/permissions/`, `/delegations/` | IAM |
| `/credit-products/`, `/product-categories/`, … | Catalogue |
| `/clients/` | Clients |
| `/credit-applications/` | Dossiers (+ actions submit, disburse, …) |
| `/financial-analyses/`, `/field-visits/`, `/loans/` | Crédit annexes |
| `/workflow-definitions/`, `/approval-tasks/`, … | Workflow |
| `/documents/`, `/document-categories/` | GED |
| `/guarantees/`, `/dation-requests/`, `/guarantee-releases/` | Sûretés |
| `/sureties/`, `/surety-engagements/` | Cautions |
| `/contract-templates/`, `/generated-contracts/` | Contrats |
| `/cbs-connectors/`, `/integration-logs/` | Core Banking |
| `/collection-cases/`, … | Recouvrement |
| `/audit-logs/` | Audit |
| `/reporting/dashboard/`, `/reporting/group-consolidation/`, `/reporting/group-breakdown/` | Reporting |
| `/notification-settings/`, `/notification-logs/` | Notifications |
| `/health/`, `/metrics/` | Exploitation |

## 4. Actions métier notables

### Dossier
- `POST /credit-applications/{id}/submit/`
- `POST /credit-applications/{id}/cancel_submission/`
- `POST /credit-applications/{id}/disburse/`

### Contrats
- `POST /generated-contracts/generate/`  
  Ajouter `?async=1` pour file Celery (`202` + `task_id`).
- `GET /generated-contracts/{id}/download/` — fichier ou URL présignée.

### GED
- `GET /documents/{id}/download/` → `{ url, … }`
- `POST /documents/upload_url/` fournit une URL de dépôt physique S3. Ce parcours technique ne crée pas de fiche GED. Pour verser une pièce consultable dans un dossier, utiliser le dépôt documentaire du formulaire ou de l’API GED.

### CBS
- `POST /cbs-connectors/{id}/test_operation/`
- `POST /integration-logs/{id}/retry/`

## 5. Intégration Core Banking

Chaque filiale configure un **connecteur** (protocole REST/SOAP/SFTP/BATCH, URL, auth JSON, retries).

Flux :
1. Opération métier appelle `send_operation(connector, operation, payload, idempotency_key)`.
2. Journal `IntegrationLog` (PENDING → SUCCESS / RETRY / FAILED).
3. Beat rejoue périodiquement les `RETRY`.

L’adaptateur concret dépend du `protocol` ; les connecteurs « réels » institutionnels restent à brancher selon le CBS cible.

Règla mise en place Fin Flow ↔ CBS :
- Fin Flow enregistre un prêt au **montant accordé**.
- Les **frais** sont affichés dans Fin Flow mais **prélevés par le CBS**.

**Documentation complète** (paramétrage UI/API, catalogue d’opérations, mode simulation, branchement adaptateur, dépannage) :  
→ [`12-connexion-cbs.md`](12-connexion-cbs.md).

## 6. Webhooks / événements

Pas de bus externe exposé aujourd’hui. Les effets de bord passent par :
- Celery (e-mails, SLA, snapshots, PAR, retries)
- Audit log
- Journaux CBS / notifications

## 7. Erreurs

Format DRF standard (`detail`, champs de validation).  
Handler personnalisé : `apps.common.exceptions.custom_exception_handler`.

Codes utiles : `401` (auth / MFA), `403` (permission / scope), `400` (métier), `429` (throttle), `503` (health dégradé).

## 8. Tests automatisés d’API

```bash
docker compose exec -T -w /app backend \
  sh -c "PYTHONPATH=/app DJANGO_SETTINGS_MODULE=config.settings.prod \
  python scripts/test_scale_phases.py"
```
