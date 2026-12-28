# Administration crédit et autorisation de mise en place

## Parcours

1. Le circuit de crédit rend sa décision d'approbation.
2. L'administrateur crédit contrôle le dossier approuvé : KYC, apport, sûretés,
   formalités, contrats et signatures selon la politique, assurance et réserves.
3. Il enregistre son contrôle documenté, puis clique explicitement sur
   **Autoriser la mise en place**.
4. Le dossier passe en **Mise en place en attente**.
5. Le service habilité exécute le décaissement selon le réglage de la filiale.
   En mode local, il enregistre le prêt et l’échéancier dans FinFlow. Cette action
   ne déclenche aucun transfert de fonds. En mode CBS, il transmet le dossier et
   FinFlow attend la confirmation du versement pour enregistrer le prêt et son échéancier.

### Suivre une transmission CBS

| Statut du dossier | Action de l’équipe crédit |
|---|---|
| En attente de confirmation CBS | Le CBS a reçu la demande. Conserver sa référence et attendre le retour de versement. |
| Décaissement refusé par le CBS | Examiner le motif et vérifier le résultat bancaire avant toute autre opération. |
| Décaissement CBS à rapprocher | Contrôler l’opération dans le CBS et réunir un justificatif bancaire du dossier. Un utilisateur habilité à autoriser la mise en place, distinct de l’exécutant, enregistre la conclusion sur la base d’une pièce vérifiée par un autre utilisateur. |
| Mis en place | Le prêt et ses échéances sont consultables. Un second retour de confirmation conserve le prêt existant. |

À la mise à jour, les anciens prêts actifs dont les traces montrent une transmission CBS sans preuve de versement peuvent passer en rapprochement. Le dossier et son historique restent disponibles pour ce contrôle. Les opérations locales et les prêts importés ont leur propre traitement.

L'autorisation préalable est obligatoire. Le champ historique
`require_final_review` est conservé en lecture seule avec la valeur vraie.
L’autorisation conserve la date de mise à disposition et le calendrier des paiements. Un report qui modifie la date d’effet ou les échéances demande une nouvelle autorisation.
Un client devenu inactif reste consultable dans ses dossiers existants. La soumission, l’approbation et la mise en place d’un nouveau crédit sont suspendues jusqu’à la régularisation de son statut.
Les exigences de contrats, signatures, pièces, formalisation et délais restent
paramétrables. Une autorisation ne permet pas de contourner une réserve.

Pour une réserve documentaire, le décideur peut indiquer que la pièce est obligatoire. Sa levée puis sa confirmation contrôlent le justificatif lié au dossier. Lorsque le visa documentaire indépendant est activé, le déposant et le dernier remplaçant ne peuvent pas valider cette version. Un rejet exige un motif actif de la filiale. L’historique identifie aussi les interventions réalisées au titre d’un pouvoir administratif exceptionnel et leur justification.

## Habilitations

Le nouveau rôle métier **Administrateur crédit** est distinct de
l'Administrateur filiale et dispose de la lecture métier et des droits
documentaires nécessaires. Les permissions restent attribuables dans les rôles.

| Permission | Action |
|---|---|
| `credits.review_setup_creditapplication` | Contrôler et demander des compléments |
| `credits.authorize_setup_creditapplication` | Autoriser ou retirer l'autorisation |
| `credits.disburse_creditapplication` | Droit commun de transmission conservé pour compatibilité |
| `credits.execute_setup_creditadmin` | Transmettre au titre de l'administration crédit |
| `credits.execute_setup_operations` | Transmettre au titre des opérations |

Les opérations ne reçoivent pas les droits de contrôle ou d'autorisation dans
leur pack par défaut. L'administrateur filiale conserve son pack complet et le
superutilisateur sa supervision technique ; ils doivent également enregistrer
le contrôle et l'autorisation avant une nouvelle transmission.

## Configuration

Dans **Administration → Connecteurs CBS**, le **Mode de décaissement** détermine
si le prêt est enregistré localement ou transmis au CBS. Le réglage de création
des clients est indépendant.

Dans **Administration → Politique crédit → Décision et décaissement** figurent les règles suivantes.

- Le **Service chargé du décaissement** peut être les Opérations (par défaut) ou
  l’Administration crédit.
- **Exécutant différent de l'auteur de l'autorisation** : en mode Administration
  crédit, son activation impose deux personnes habilitées distinctes.
- La contrainte historique d'un exécutant différent du demandeur reste
  distincte. L'autorisation crée normalement la demande nominative : pour
  autoriser et transmettre soi-même, les deux contraintes doivent être désactivées.

L'exigence historique d'une demande préalable est satisfaite par la demande
nominative créée lors de l'autorisation. Les configurations restent propres
à chaque établissement.

## Compléments et traçabilité

**Demander des compléments** conserve l'accord, inscrit le motif et invalide le
contrôle ainsi que l'autorisation. Un nouveau contrôle puis une nouvelle
autorisation sont nécessaires. **Retirer l'autorisation** conserve son motif,
son auteur et sa date. Une mise en place déjà confirmée ne peut être retirée ici.
Si les conditions approuvées doivent changer, le réexamen existant relance le
circuit ; une demande en attente doit d'abord être annulée.

L'autorisation conserve auteur, date, motif, contrôle utilisé, empreintes du
dossier et des preuves, politique et service exécutant. La transmission conserve
son exécutant et sa date. Ces événements apparaissent dans la chronologie.

Une modification du dossier, des preuves ou de la politique impose un nouveau
contrôle et une nouvelle autorisation. Le changement de mode de décaissement ou
de service exécutant impose également de renouveler ces validations. Les contrôles sont rejoués
avant l'appel CBS et avant la confirmation locale. Un retour reçu pendant une
révocation reste dans le journal d'intégration et exige une régularisation.

## Déploiement et instance locale

Migrations : `credits/0034_alter_creditapplication_options_and_more.py` et
`accounts/0009_credit_setup_roles.py`. La seconde provisionne les permissions
et le rôle sur les établissements existants. Les anciens groupes habilités à
transmettre conservent cette capacité au titre des opérations.

Les dossiers déjà mis en place sont conservés. Les dossiers approuvés ou en
attente doivent recevoir le nouveau contrôle et l'autorisation : aucune
autorisation rétroactive n'est créée automatiquement.

Compte local ajouté : **`fil01_admin_credit`**, mot de passe initial
**`FinFlow2026!`**. **`fil01_operations`** transmet dans le mode par défaut.
Les mots de passe des comptes existants ne sont pas réinitialisés.

Le design et la feuille de style sont conservés. Les bilans de tests des
documents précédents décrivent l'état antérieur à cette évolution du parcours.

## Suivi des prêts locaux après la mise en place

Pour un prêt décaissé localement et sans référence de suivi CBS, **Prêts → Rapprocher un relevé** permet de saisir un arrêté de caisse ou de banque. L’agent doit disposer des droits de consultation du prêt et de la pièce, ainsi que du droit d’ajouter un encaissement. Il choisit une pièce du dossier vérifiée par un autre utilisateur.

Saisir la date et la référence de l’arrêté, le capital restant dû, le solde total et l’impayé dans la devise affichée. Ajouter les versements identifiés avec leurs références et dates de valeur. Les nouveaux mouvements s’imputent dans l’ordre des échéances. Une référence déjà rapprochée conserve sa première imputation. Le portefeuille permet de filtrer les prêts locaux sans arrêté du jour. Le calcul du portefeuille à risque retient le capital documenté à la date observée.
