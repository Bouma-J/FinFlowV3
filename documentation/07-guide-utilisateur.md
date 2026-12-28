# 07 — Guide utilisateur

Guide orienté **opérateurs** de la SPA (http://localhost:8080 en Docker Compose démo).

## 1. Connexion

1. Ouvrir l’application.
2. Saisir identifiant / mot de passe.
3. Si FinFlow vous demande un second facteur, suivez l’indication affichée après votre mot de passe.
   - **E-mail**. Consultez la boîte correspondant à l’adresse masquée et saisissez le code à six chiffres. Il est valable dix minutes et utilisable une fois. Vous pouvez demander un nouvel envoi après une minute. Utilisez alors le code du dernier message.
   - **Application d’authentification**. À la première connexion, ajoutez la clé affichée dans Microsoft Authenticator, Google Authenticator ou une autre application compatible TOTP. Choisissez un code basé sur le temps. Saisissez le code à six chiffres généré par l’application, puis un code courant à chaque nouvelle connexion.
4. Utilisateur **Groupe** : choisir une **filiale** dans la barre supérieure avant de créer des objets.

### Reprendre une saisie après une période d’inactivité

Si FinFlow demande de vous reconnecter pendant que vous travaillez, laissez l’onglet ouvert. Saisissez votre mot de passe puis, si votre compte l’exige, votre code MFA. Vous retrouvez la même page dans la même filiale, avec les valeurs saisies et les fichiers sélectionnés. Vous pouvez alors poursuivre et enregistrer le formulaire.

Cette reprise conserve le travail en mémoire dans l’onglet. Enregistrez le brouillon avant de fermer ou de recharger la page, ou de quitter pour changer de compte.

## 2. Tableau de bord

- Vue **filiale** : encours d’instruction, portefeuille, clients, garanties, risque.
- Vue **Groupe** (admin Groupe) : consolidation multi-filiales ; filtres pays / zone / produit…
- Les indicateurs peuvent provenir d’un **snapshot** précalculé (rafraîchi régulièrement).

## 3. Clients

Menu **Clients** → Nouveau / Ouvrir.

- Choisir le type (particulier, professionnel, entreprise).
- Renseigner identité ou données société, contacts, KYC.
- Joindre les pièces (CNI, RCCM…) via la GED du dossier client.

## 4. Dossier de crédit

### Création
1. **Dossiers** → Nouveau dossier.
2. Sélectionner client, produit, agence.
3. Saisir montants, taux, durée, mécanisme, frais (+ frais additionnels).
4. Compléter le diagnostic / plan de financement selon le formulaire.
5. Enregistrer (statut **Brouillon**).

### Analyse
- Depuis le dossier : créer / éditer une **analyse financière**.
- Cocher **analyse de référence** (obligatoire pour soumettre).

### Garanties & cautions
- Ajouter les sûretés et/ou cautions liées au dossier.
- Saisir la devise du plafond de chaque caution. Un plafond positif couvre les engagements dans cette devise. Pour couvrir un dossier dans une autre devise, ajouter son propre plafond documenté. Le disponible est calculé séparément pour chaque devise. Un montant de zéro laisse les engagements ouverts sans plafond. La fiche indique les engagements par devise et conserve les engagements appelés jusqu’à leur libération.
- Si un plafond historique affiche « devise à confirmer », vérifier l’acte de cautionnement, puis enregistrer la devise et le montant convenus dans la fiche. Si un engagement ouvert porte sur une devise sans plafond confirmé, le disponible reste à rapprocher. Toute augmentation de l’exposition sous ce plafond nécessite de régulariser les engagements concernés.

### Soumission
- **Soumettre** lance le circuit d’approbation.
- En cas de retour : corriger puis resoumettre.

### Décision (validateur)
Menu **Tâches** / panneau de décision sur le dossier :
- Approuver / Retourner / Rejeter
- Motif de rejet si configuré
- Lever les conditions suspensives si présentes

### Contrats & mise en place
1. Générer les contrats (modèles admin).
2. Après approbation et conditions OK : **Mettre en place**.
3. Le capital du prêt = **montant accordé** ; les frais sont gérés par le CBS.

## 5. Garanties transverses

- Liste **Garanties** : consultation / mouvements.
- **Mains levées** : processus client + contrôle solde CBS.
- **Dations** : biens en paiement d’une créance (couverture contrôlée).

## 6. Recouvrement

Menu **Recouvrement** (`/recouvrement`) :
- liste filtrable (PAR, stade, mon portefeuille, recherche) ;
- fiche dossier : situation, échéancier, encaissement (répartition FIFO sur les échéances), actions de relance, promesses ;
- changement de stade (amiable → précontentieux → contentieux / clôturé).

Les retards PAR sont recalculés automatiquement (batch nocturne). Un encaissement soldant le prêt clôture le dossier et passe le prêt en **Soldé**.

## 7. Administration filiale (droits requis)

| Écran | Usage |
|-------|--------|
| Utilisateurs | Comptes, rôles, agences, périmètre. L’**admin Groupe** peut cocher « Administrateur filiale » : accès **admin + métier** (clients, dossiers, garanties…) **uniquement** sur la filiale sélectionnée. |
| Rôles | Permissions Django par rôle |
| Produits | Catalogue crédit |
| Circuits | Étapes, SLA, rôles validateurs |
| Connecteurs CBS | URL, protocole, auth, simulation, tests — voir [12 — Connexion au CBS](12-connexion-cbs.md) |
| Contrats (modèles) | Templates Word/Excel |
| Notifications | SMTP filiale, expéditeur, alertes circuit — voir [05 §6](05-configuration.md) |
| Agences | Structure organisationnelle |

## 8. Administration Groupe

- Création / paramétrage des **filiales**.
- Consolidation reporting.
- Supervision globale (`/metrics` côté API).

## 9. Bonnes pratiques utilisateur

- Toujours sélectionner la bonne filiale (Groupe).
- Ne pas partager les comptes ; activer le MFA sur les profils sensibles.
- Vérifier le **montant accordé** avant mise en place.
- Archiver / purger les documents lourds pour respecter le **quota GED**.

## 10. Réaménagement, passage en perte et arrêtés de portefeuille

Le chargé d’affaires prépare une restructuration depuis le prêt ou le dossier de recouvrement. La simulation reprend le capital bancaire attesté du jour ou, pour un prêt local, le dernier relevé rapproché du jour. Le décideur indépendant revérifie ce capital avant de donner son accord. Les conditions et les échéances restent consultables dans la demande.

À la réception de l’avenant exécuté, le comptable choisit **Rapprocher l’exécution**, indique la référence du mouvement, sa source, sa date de valeur et le montant dans la devise du prêt. Il sélectionne la preuve du dossier déjà vérifiée par une autre personne, rapproche les dates et montants du nouvel échéancier, puis confirme. Le dossier conserve la version précédente des échéances et l’identité du comptable. Si les conditions ou les règlements ont changé, le décideur peut retirer l’autorisation en motivant la non-exécution et faire reprendre la demande.

Pour le passage en perte, la première approbation laisse le prêt actif et la perte autorisée visible dans le portefeuille. Le comptable rapproche la radiation avec une pièce distincte de l’arrêté de capital. Cette étape clôt le recouvrement ordinaire et maintient la trace de la dernière situation d’impayé. Les versements de capital sur une créance radiée se suivent ensuite par **Rapprocher une récupération de capital**. Une ancienne radiation marquée historique doit recevoir sa référence et sa preuve comptable avant toute récupération. Le tableau de bord sépare les radiations comptabilisées, les autorisations en attente, les historiques à justifier et les récupérations.

Le droit **Rapprocher les écritures de perte, de récupération et de restructuration** s’attribue dans les rôles de comptabilité avec la lecture des justificatifs du dossier. Le décideur et le comptable chargé du rapprochement doivent être distincts.

Le tableau de bord propose **Arrêtés du capital brut par devise** aux utilisateurs habilités sur toute la filiale. Le préparateur dépose une balance GED de filiale, la fait vérifier, indique date, devise, référence et capital du grand livre, puis capture l’inventaire à la date du jour. Chaque version conserve les prêts, observations, écarts et couvertures par canal. Un autre utilisateur habilité peut viser la dernière version si le rapprochement est complet. Pour documenter un ajustement, reprendre la date et la devise, indiquer la version précédente et motiver la révision. Après le jour de l’arrêté, une révision conserve le périmètre initial et relit les observations datées de ce jour. Les actions de préparation, consultation et visa s’attribuent séparément dans les rôles.

L’arrêté présente séparément le cumul des écritures de radiation et celui des récupérations de capital, jusqu’à sa date de valeur incluse. Les références et les pièces rapprochées figurent dans l’inventaire de la version.

## 11. Réclamations clients

Le registre **Réclamations** accepte les dépôts en agence, par téléphone, courrier ou canal externe. Depuis un dossier de crédit, le lien ouvre le registre filtré et renseigne le dossier sur le formulaire. Saisir la référence du réclamant, le service, le motif et l’heure effective du dépôt. Chaque remise de récépissé ou de réponse et chaque recours conserve sa date effective, l’agent, la référence de preuve ou de traitement externe, ainsi que la suite donnée. Le service chargé du dossier assure lui-même la transmission au client par son canal de remise habituel.

Le chargé d’affaires peut enregistrer l’entrée, le récépissé et le recours dans son périmètre. Le responsable d’exploitation peut instruire et clore la demande. L’agent d’accueil et l’instructeur identifié du crédit ne peuvent statuer sur leur propre dossier de réclamation. Le responsable du contrôle et le responsable d’exploitation peuvent exporter le registre filtré en CSV pour le suivi interne.

Dans **Politiques de traitement**, le responsable d’exploitation propose une procédure, sa date d’effet et ses délais. Le responsable du contrôle publie la procédure. L’accès exige le périmètre filiale. Une nouvelle date d’effet permet de conserver les règles antérieures. Une plainte reçue avant le paramétrage peut être enregistrée immédiatement, puis rattachée à la politique couvrant sa date réelle de dépôt. Le registre distingue les échéances restant à servir et les remises effectivement effectuées en retard.

La filiale choisit le cadre applicable à son agrément et au service concerné. La circulaire 005-2026/CB/CS vise les établissements de crédit, de paiement et de monnaie électronique opérant dans l’UMOA. Une institution de microfinance doit renseigner la procédure correspondant à son propre cadre. Le profil UMOA applicable à partir du 1er janvier 2027 plafonne le récépissé à sept jours calendaires, la réponse à un mois calendaire, ou à dix jours calendaires pour le paiement et la monnaie électronique. Le délai de réponse court de la remise du récépissé. La politique interne permet de paramétrer les autres cas. [Circulaire n° 005-2026/CB/CS, articles 1, 3 à 7 et 17](https://www.cb-umoa.org/sites/default/files/2026-12/CIRCULAIRE%20N%C2%B0%20005-2026-CB-CS%20RELATIVE%20AU%20TRAITEMENT%20DES%20RECLAMATIONS%20DES%20CLIENTS%20DES%20ETABLISSEMENTS%20AGREES%20DANS%20L%E2%80%99UMOA.pdf)

## Cession d’un bien reçu en dation

L'agent sélectionne le dossier d'un seul prêt. Le CBS doit confirmer le client, la référence du prêt, la devise et le solde du jour. Pour un prêt local, le dossier utilise le relevé du jour rapproché sur pièce. Une situation globale du client demande un rapprochement par prêt.

La décision de dation clôturée met le bien en attente de transfert. La comptabilité déclare l'acte de transfert et l'écriture d'entrée à l'actif, puis la somme effectivement éteinte sur ce prêt, avec des pièces distinctes et un visa indépendant pour chaque opération. Un dossier historique dont le solde initial est global nécessite d'abord le rapprochement du solde individuel à la date de décision. Une fois le transfert et l'extinction justifiés, la comptabilité enregistre chaque vente encaissée sur le bien acquis. Elle précise l’acquéreur, la référence du mouvement, sa date de valeur, le prix et les frais de cession dans la devise du bien. Elle choisit deux documents GED vérifiés, l’acte et le justificatif de mouvement. Le chef comptable ou le responsable administratif et financier motive sa décision de visa. Chaque acteur doit avoir accès au dossier et aux pièces.

Une seule dation peut réserver la créance d’un prêt à la fois. Une proposition ultérieure exige des transferts et une extinction comptable visés, ainsi qu’une nouvelle situation individuelle cohérente avec le résiduel. Toute différence non expliquée doit être rapprochée.

Le résiduel estimé à la décision de dation ne débloque pas le recouvrement. Une fois les transferts des biens et l’extinction partielle du prêt visés, les opérations peuvent reprendre sur le solde du prêt. Si la créance est intégralement éteinte, le recouvrement attend la confirmation du solde. Les personnes habilitées peuvent verser les justificatifs comptables et actes à la GED du bien après la décision.

Le registre présente séparément la valorisation lors de la dation, le produit net de la vente et les montants effectivement imputés sur la dette, restitués au client ou attribués à l’établissement. Chaque répartition se fonde sur un acte et son mouvement bancaire ou comptable. Une déclaration en attente réserve le montant jusqu’au visa ou au rejet. La restitution requiert le client bénéficiaire et une preuve de paiement. Le rapprochement enregistre un mouvement déjà réalisé auprès de la banque ou dans le grand livre.
## Relances de recouvrement par SMS

Dans **Administration → Notifications**, la filiale active les SMS, désigne son prestataire, saisit la référence de sa politique de contact et précise si elle exige un accord explicite. L’interrupteur serveur `FEATURE_SMS` doit être activé pour préparer une remise. Une opposition enregistrée sur le numéro concerné bloque la préparation et la remise, y compris en mode manuel.

Depuis le dossier de recouvrement, **Suivi des remises SMS** permet d’enregistrer la référence de l’accord ou de l’opposition pour le numéro international du client. **Préparer la relance SMS** crée un bordereau. Le traitement des relances planifiées utilise le même circuit. Une relance planifiée bloquée reste à traiter. FinFlow vérifie à nouveau la politique, le numéro et l’impayé lors du retrait.

L’agent retire le bordereau, télécharge son fichier JSON et le transmet par le canal sécurisé convenu avec le prestataire. Le prestataire doit restituer l’identifiant de bordereau dans ses échanges. Le message invite le client à contacter son agence. Dans le suivi, enregistrer l’identifiant du message, l’horodatage et la référence du justificatif d’acceptation, de remise ou de rejet. Une réponse incertaine oblige à consulter le prestataire avant toute nouvelle remise. La reprise après rejet définitif conserve l’identifiant interne du bordereau. Si un identifiant externe a déjà été attribué, la procédure de reprise doit le conserver.

L’intégration livrée fonctionne par bordereau et saisie des accusés externes. Avant mise en service, la filiale doit valider le format, le canal, les significations d’acceptation et de remise, la recherche par référence et les règles de dédoublonnage avec son prestataire. Les preuves originales restent conservées dans son système de remise ou d’archivage, sous les références consignées dans FinFlow.

## Remise juridique de capital après radiation

Une radiation rapprochée ouvre le suivi du capital après sa sortie du bilan. Le dossier de crédit, son PDF et le dossier de recouvrement distinguent le capital radié, les encaissements ultérieurs, le capital remis par acte et le capital restant dû. L’arrêté ventile ces montants par devise et par date d’effet. Une radiation de 12 000 XOF, une remise validée de 3 000 XOF et une récupération de 2 000 XOF laissent 7 000 XOF de capital à suivre hors bilan.

1. Dans les pièces du dossier de crédit, déposer l’acte signé sous la catégorie **Acte signé de remise de créance**. Un autre intervenant vérifie le fichier.
2. Dans le dossier de recouvrement, ouvrir le passage en perte comptabilisé puis **Déclarer une remise juridique de capital**. Reprendre sur l’acte sa référence, la date d’effet, le capital, la devise et le signataire ou organe habilité avec sa délégation.
3. Un responsable disposant de l’habilitation juridique consulte la version conservée, vérifie la portée et les pouvoirs du signataire puis enregistre son visa motivé. Le capital est diminué au visa favorable. Après un refus, le motif et la pièce restent consultables. Les actes rectificatifs portent leur propre référence.
4. La comptabilité rapproche séparément chaque paiement sur son justificatif de mouvement. Par exemple, après la remise de 3 000 XOF, un paiement de 2 000 XOF réduit de nouveau la créance. Un acte de remise ne peut justifier un encaissement. Le cumul des paiements et des remises approuvées est plafonné au capital radié.

Le profil standard Assistant juridique peut soumettre un acte. Le Responsable juridique peut le constater sous réserve d’indépendance. Pour les profils personnalisés, les droits sont `collections.add_writeoffrelease`, `collections.authorize_writeoffrelease` et l’accès aux documents. Appliquer la migration `collections.0017_write_off_legal_release` et synchroniser les profils standard lors du déploiement. La filiale détermine les délégations de signature applicables aux actes reçus. Le registre couvre le capital et conserve les preuves des décisions. Les intérêts, pénalités et incidences fiscales requièrent un traitement séparé.
