# 08 — Administration et sécurité

## 1. Modèle de sécurité

| Couche | Mécanisme |
|--------|-----------|
| Authentification | JWT access + refresh |
| Session API | Stateless ; refresh rotaté et blacklisté |
| Autorisation | Permissions Django + rôles filiale |
| Isolation données | `tenant_id` + `data_scope` + agences |
| Abus | Throttles API + login |
| Traçabilité | Audit log + journaux notif / CBS |

## 2. RBAC

1. Créer un **rôle** filiale (ex. Chargé d'affaire).
2. Lui attribuer des **permissions** (codenames Django).
3. Affecter le rôle aux **utilisateurs**.
4. Régler `data_scope` et les agences.

Les API crédit / clients appliquent réellement ces permissions
(`HasModelPermission` + packs bootstrap). Sans le droit correspondant,
l’action est refusée (403), pas seulement masquée dans l’UI.

### Packs bootstrap (création de filiale)

Le provisionnement d’une filiale prévoit **25 rôles**. Leurs droits sont consultables dans **Administration → Rôles & droits**.

| Rôle | Contenu typique |
|------|-----------------|
| **Administrateur filiale** | Pack complet (tous modules métier + paramétrage) : clients, dossiers, garanties, recouvrement, admin — **uniquement** sa filiale |
| **Administrateur crédit** | Contrôle final et autorisation de mise en place. Exécution lorsque la politique de la filiale désigne ce service et que la séparation des acteurs le permet. |
| **Chargé d'affaire** | Instruction : clients, dossiers (création / édition créateur), analyses, garanties, cautions, contrats générés — pas de mise en place |
| **Chef d'agence** | Même pack instruction (validation 1er niveau via groupe circuit) |
| **Analyste crédit et risque** | Analyses / visites / documents uniquement — **pas** de création ni d’édition des champs dossier |
| **Responsable crédit et risque** | Lecture large + contributions analyse — pas d’édition dossier ni paramétrage |
| **Responsable exploitation** | Lecture transverse activité |
| **Responsable retails** | Portefeuille retail (lecture + contributions limitées) |
| **Comité de crédit** | Lecture + contributions analyses/visites en circuit — pas de création de dossier |
| **Directeur Général** | Lecture quasi complète — **pas** de mise en place ni admin technique |
| **Lecteur** | Consultation seule (clients, dossiers, garanties, contrats, circuit, recouvrement) — **aucune** écriture ni décision |
| **Responsable des opérations** | Contrats générés, main levée / dation, **validation de la mise en place**, CBS |
| **Assistant des opérations** | Contrats générés + **initiation** de la mise en place (à valider par le responsable) |
| **Responsable Juridique** / **Assistant juridique** | Lecture transverse (exploitation + recouvrement) + contentieux / intervenants ; Resp. : main levée / dation ; Assist. : contentieux sans initiation ML/dation |
| **Responsable / Assistant recouvrement** | Module recouvrement + initiation dation (+ lecture clients / dossiers / circuit) |
| **Responsable administratif et financier** | Lecture transverse + pilotage encaissements / recouvrement financier + audit |
| **Chef comptable** | Lecture prêts / clients / CBS + gestion des remboursements (y compris suppression) |
| **Comptable** | Lecture prêts / clients + saisie / modification des remboursements |
| **Responsable / Assistant contrôle interne** | Lecture large + piste d'audit |
| **Responsable / Assistant Audit** | Piste d'audit + lecture métier pour investigations |

Les anciens rôles bootstrap **Analyste crédit** et **Responsable agence** sont
retirés lors de la synchronisation lorsqu’ils sont sans utilisateur et qu’aucun circuit ni aucune tâche ne les utilise.

#### Mise en place (séparation des pouvoirs)

1. L’administration crédit contrôle les pièces, les conditions et l’accord, puis autorise la mise en place.
2. L’exécutant doit détenir le droit de décaissement et celui du service désigné dans la politique de sa filiale. Les règles de séparation configurées s’appliquent à chaque dossier.
3. En mode local, FinFlow enregistre le prêt et son échéancier. En mode CBS, la confirmation du système bancaire précède cet enregistrement.

Les ViewSets métier (`TenantScopedViewSet`) appliquent `HasModelPermission` par défaut.
Exceptions : décisions workflow (`decide` / levée de réserves) = groupes de circuit ;
admin Django = `/django-admin/`.

La validation d’étape reste basée sur le **groupe du circuit**
(`ApprovalStep.required_group`), en plus des droits Django de consultation.

Resynchroniser les packs sur les filiales existantes :

```bash
docker compose exec backend python manage.py sync_role_packs
```

### Administrateur filiale (provisionné par l'admin Groupe)

L’admin Groupe sélectionne une filiale puis, dans **Administration → Utilisateurs** :
- coche **Administrateur filiale**, ou
- appelle `POST /api/v1/users/provision-filiale-admin/`.

Effets :
- rattachement à la filiale (`data_scope = TENANT`) — **aucune** donnée des autres filiales ;
- `is_staff = True` (menus Administration) ;
- rôle **Administrateur filiale** : pack métier complet (clients, crédit, GED, workflow, CBS, garanties, recouvrement, etc.) **en plus** du paramétrage.

Permissions métier notables :
- `credits.disburse_creditapplication`
- `credits.initiate_disburse_creditapplication`
- `guarantees.initiate_dationrequest`
- `guarantees.initiate_guaranteereleaserequest`

Alignement des nouvelles actions recouvrement / ML :
- Stade, prochaine action, relance → `collections.change_collectioncase`
- Restructuration / radiation → `collections.add_loanrestructure` / `add_writeoff`
- Encaissement sur dossier → `collections.add_repayment`
- Dépôt acte signé (main levée) → initiateur **ou** validateur du circuit

L’administration technique (`/django-admin/`) est réservée aux utilisateurs staff de niveau Groupe et aux superutilisateurs staff.

## 3. Authentification à deux facteurs par utilisateur

Dans **Administration → Utilisateurs**, ouvrez **Modifier** sur le compte concerné. Dans **Méthode MFA**, choisissez **Application d’authentification** ou **E-mail**. Cochez **Exiger l’authentification à deux facteurs (MFA) pour ce compte** si le titulaire doit utiliser ce facteur à chaque connexion, puis enregistrez. Ces réglages sont également disponibles à la création. La colonne **MFA** indique l’état de chaque compte.

Avec l’application, le titulaire associe la clé à sa première connexion. Avec l’e-mail, vérifiez l’adresse enregistrée et la capacité de FinFlow à y acheminer les messages. Le serveur utilise le SMTP de la filiale lorsqu’il est configuré, ou le service d’envoi de l’instance. Le bouton **Tester l’envoi** dans les paramètres des alertes e-mail permet de contrôler la remise au serveur de messagerie. À la connexion, FinFlow demande le code reçu après la saisie des identifiants.

Une modification de la méthode d’un compte déjà activé, ou de son adresse lorsque le MFA par e-mail est actif, ferme les sessions existantes. Le titulaire doit confirmer le nouveau facteur à sa prochaine connexion à FinFlow, y compris si l’activation était volontaire. Pour un compte facultatif, **Mon profil → Authentification à deux facteurs** permet d’activer la méthode attribuée ou de la désactiver avec le mot de passe et un code. Décocher l’obligation dans l’administration laisse le facteur déjà configuré actif.

### Délai d’inactivité

Dans **Administration → Utilisateurs**, renseignez **Délai d’inactivité (minutes)** à la création ou à la modification du compte. Le délai initial est de 2 minutes. Les valeurs admises vont de 1 à 1 440 minutes. Une modification s’applique aussi aux sessions ouvertes, à partir de leur dernière activité.

La saisie et les interactions dans FinFlow prolongent la session. Les actualisations automatiques en arrière-plan et le renouvellement des jetons laissent courir le délai. À l’expiration, le titulaire se reconnecte dans l’onglet ouvert pour reprendre son travail.

Dans l’administration technique Django, **Se reconnecter** ouvre l’authentification dans un second onglet. Après confirmation, revenez au formulaire d’origine et choisissez **Reprendre** si la fenêtre de verrouillage est encore visible.

Lors de la première mise à jour qui introduit ce réglage, les sessions ouvertes avec l’ancienne version nécessitent une nouvelle connexion. Invitez les utilisateurs à enregistrer leur saisie avant le déploiement.

## 3 bis. Mots de passe

| Événement | Comportement |
|-----------|--------------|
| Création utilisateur (Groupe ou filiale) | Mot de passe **généré** + envoyé par e-mail ; `must_change_password=True` |
| Régénération admin | `POST /users/{id}/reset-password/` → nouveau MDP temporaire + e-mail |
| Première connexion / après reset | Redirection vers `/changer-mot-de-passe` |
| Changement volontaire | Menu utilisateur → **Mon profil** → formulaire ; ou `POST /users/me/change-password/` |

L’e-mail est **obligatoire** à la création.  
Configurer l’e-mail **par filiale** : Administration → **Alertes e-mail** (SMTP + expéditeur).  
Détail : [`05-configuration.md` §6](05-configuration.md).

### Alertes de circuit et reprise

La filiale règle séparément les courriels d’ouverture d’étape, d’approbation, de rejet et de renvoi pour correction. Pour une ouverture ou une décision, le journal affiche le nombre d’envois tentés et la date de reprise prévue. Une erreur de livraison transitoire confirmée ouvre au maximum deux nouvelles tentatives. Les droits et destinataires sont revérifiés à chaque tentative. Lorsque la réponse SMTP laisse la remise incertaine, l’exploitation peut vérifier le journal du serveur de courrier.

## 4. Quotas GED

Sur chaque filiale :
- `ged_quota_bytes` (défaut 10 Go)
- `ged_used_bytes` (maintenu à l’upload / suppression)

Un upload qui dépasserait le quota est **refusé**.  
Augmenter le quota via API tenants / admin.

### Suivi des renouvellements

Dans **GED → Pièces à renouveler**, les gestionnaires consultent les échéances de leur périmètre et prennent en charge les pièces à traiter. La liste quotidienne privilégie les pièces obligatoires de la liste du produit et comprend les catégories soumises au suivi d’expiration. Le déposant est proposé lorsqu’il est toujours habilité. Une pièce sans responsable est disponible à la prise en charge.

La clôture associe une nouvelle preuve vérifiée du même dossier et portant une date ultérieure. Pour la pièce source mise à jour, le traitement quotidien vérifie également le changement de contenu. Le préavis initial et l’intervalle des rappels se règlent dans **Administration → Alertes e-mail → Renouvellements GED**. Un intervalle de zéro conserve la liste et désactive ses rappels par courriel.

## 5. Audit

- Journalisation automatique des objets `TenantScopedModel`.
- Consultation : menu **Piste d’audit** / `GET /audit-logs/`.
- Rétention : `AUDIT_RETENTION_DAYS` (purge Celery nocturne).

## 6. Secrets et accès infra

- Ne pas exposer MinIO/Postgres sans authentification forte hors réseau de confiance.
- Rotation périodique : `DJANGO_SECRET_KEY`, mots de passe DB, clés S3, SMTP.
- Limiter CORS aux origines légitimes.
- Activer HTTPS de bout en bout en production.

## 7. Admin Django

URL : `/django-admin/`  
(les routes `/admin/*` sont réservées à l’administration FIN_FLOW dans la SPA)  
Utile pour : inspection modèles, correction ponctuelle, supervision snapshots reporting, connecteurs.

Accès réservé aux comptes `is_staff` / superuser.

## 8. Délégations

Permettent de transférer temporairement les pouvoirs d’un valideur à un collègue (congés, absence).  
Configurer via API `/delegations/` ou écran admin utilisateurs selon droits.
### Visa des droits financiers et des connexions CBS

Dans la filiale active, les écrans **Rôles & droits**, **Utilisateurs** et **Connecteurs Core Banking** affichent les demandes de visa. Une modification matérielle des pouvoirs financiers ou du routage d’un connecteur actif prend effet à son approbation. Le demandeur voit le statut en attente. Une création de compte ordinaire peut être suivie d’une demande d’affectation du rôle sensible.

Le valideur doit disposer du droit de consultation des demandes, du visa `accounts.approve_sensitivechange` et du droit de gestion correspondant. Il intervient sous un autre compte. Pour une affectation, le bénéficiaire ne peut pas viser sa propre demande. Un rôle attribué au valideur requiert lui aussi un autre signataire. La proposition présente la destination et les opérations concernées. Les identifiants secrets restent masqués. Si l’état a changé, le valideur refuse la demande périmée et le gestionnaire soumet une nouvelle proposition.

La **revue périodique des habilitations**, dans **Rôles & droits**, fige les comptes de la filiale dotés des pouvoirs financiers suivis, les rôles, droits directs et périmètres d’agence. Le préparateur renseigne une référence et la date de la prochaine revue. Le second utilisateur valide la photographie ou la renvoie pour correction. Les comptes techniques et d’administration transversale du Groupe sont à contrôler dans la revue Groupe. Les accès d’amorçage et les interventions directes d’exploitation relèvent des procédures d’administration du Groupe.

### Conservation d’une pièce en cas de litige

Dans la GED, le détenteur de `documents.hold_document` peut geler une pièce puis lever le gel avec un motif. La durée de conservation après retrait se règle par catégorie. Un champ vide applique le délai général et la valeur zéro impose une conservation sans purge automatique. Un justificatif déjà utilisé pour une décision ou un mouvement reste consultable dans sa version d’origine. Une correction se dépose sur une nouvelle pièce. Le journal conserve les changements de gel et les événements liés pendant le gel.
