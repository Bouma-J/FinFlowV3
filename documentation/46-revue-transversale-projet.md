# FinFlow · Revue du projet par module

Revue du 20 décembre 2026 sur la version de travail locale.

## Avis pour la direction

Le système couvre l’instruction, la décision, le décaissement et le suivi du crédit. Sa principale force est la possibilité de retrouver le dossier, l’analyse de référence, les avis et le prêt associé. Les écarts les plus importants se situaient aux passages entre modules. Un échéancier pouvait différer entre la simulation, la fiche et le PDF. Un tableau de bord pouvait additionner des devises. Un destinataire de rappel pouvait être retenu après la fin de son mandat. Ces écarts ont été corrigés et des cas de régression les reproduisent.

La recette locale permet de retenir ces corrections pour une livraison de préproduction. Trois décisions restent particulièrement importantes pour l’exploitation bancaire. La direction crédit doit fixer la séparation exigée entre autorisation et exécution. La direction des risques doit définir la valorisation des garanties et cautions en devises différentes. Les opérations et l’intégrateur doivent convenir de la source faisant foi pour les remboursements des prêts décaissés localement.

## Résultats par module

| Module | Contrôle et résultat | Portée ou point de vigilance |
|---|---|---|
| Filiales et agences | La création d’une filiale et de ses rôles est atomique. La suppression d’une filiale neuve libère ses groupes techniques. La devise, le fuseau horaire et les coordonnées des responsables sont validés. | Les essais incluent deux filiales et deux agences pour vérifier le cloisonnement. |
| Comptes, rôles et délégations | L’API et l’administration Django contrôlent les rattachements de rôles et les incompatibilités de fonctions. Un refus de suppression préserve le rôle lié à un circuit. Un utilisateur gère son second facteur depuis son profil. | La délégation tient compte de la période de validité et de l’état des acteurs. L’identité du valideur est conservée. |
| Configuration métier | L’aperçu d’un profil applique les règles en vigueur à la date simulée. Le retrait d’une publication future libère sa date. Les verrous du Groupe et l’estimation des dossiers touchés suivent les règles effectives. | Pour la recette d’une filiale, sélectionner le produit et la date envisagés. Un paramètre local par défaut ne suffit pas à décrire tous les dossiers. |
| Clients et KYC | Les parcours d’import et de saisie manuelle ont été contrôlés. Une modification partielle conserve les éléments d’identité obligatoires des personnes physiques, personnes morales et groupements. Un effacement explicite invalide est refusé. | L’identification du client, la décision KYC et l’autorisation de crédit correspondent à trois étapes distinctes. |
| Catalogue des produits | Les bornes de montant, de durée et de taux restent cohérentes après modification d’une seule borne. Le formulaire et l’API appliquent les contrôles de durée et de taux. | Les codes produits utilisés par la filiale doivent également exister dans le référentiel de son CBS. |
| Crédit et analyse financière | L’analyse retenue est la même pour la décision, le contrôle d’ancienneté et la fiche, y compris sur les dossiers anciens sans indicateur de référence. Le nombre de périodes quotidiennes et bimensuelles a été corrigé. L’écran et le PDF reprennent les échéances enregistrées après décaissement, avec leur capital, leurs intérêts et leur épargne. | L’échéancier prévisionnel se distingue du prêt effectivement constitué. Les prêts historiques concernés par l’arrondi appellent un rapprochement individuel. |
| Circuits de validation | La fiche, les files et le compteur personnel utilisent l’éligibilité de l’étape courante. Les mainlevées, dations et formalisations y suivent le périmètre de la demande source. Les rappels respectent un intervalle de 24 heures et les limites du mandat. | Les douze circuits actifs examinés couvrent leurs tranches de décision. La présence de membres suffisants dans un rôle ne garantit pas leur disponibilité le jour d’un comité. |
| Intégration CBS | Le diagnostic restitue séparément le mode de recherche du client et le mode de décaissement. Réexécuter le bootstrap préserve les connecteurs personnalisés ou désactivés, ainsi que le choix d’une filiale ayant retiré tous ses connecteurs. Une filiale neuve conserve son initialisation. | Le calcul local et le message CBS reprennent les conditions figées lorsqu’elles sont activées. Pour un prêt in fine, confirmer avec l’intégrateur le sens du champ `nombreEcheance`. |
| Garanties | Une réévaluation met à jour la valeur retenue. Une reconduction conserve le tiers propriétaire et rattache la nouvelle garantie à l’agence du dossier destinataire. La mainlevée recoupe les références. La dation intégrale vérifie la couverture sur l’encours actualisé avant réalisation. | Une migration rattache les dations historiques à leur agence lorsque les relations disponibles permettent de la retrouver. |
| Cautions | Les engagements positifs et le plafond disponible sont contrôlés pendant la même transaction. Un plafond nul, convention existante pour un engagement sans limite, est désormais présenté comme tel. | La devise du plafond et celle de chaque engagement doivent être identifiables pour autoriser une couverture multidevise. |
| Contrats | La revue a vérifié le rattachement au dossier, la portée des modèles et les droits sur les versions et pièces signées. La génération signale un modèle sans fichier avant sa mise en file. La recette comprend emprunteurs, personnes morales, mandataires et cautions. | La validité juridique des modèles que la banque insérera relève d’une revue par la fonction juridique. |
| Documents et GED | La recherche des pièces d’un client parcourt désormais l’ensemble de ses relations. Les pièces conservées après suppression logique comptent dans le quota. Le remplacement d’un fichier tient compte de la différence de taille et de la validation de la transaction. | La recette couvre la pièce indexée par les formulaires. Le dépôt S3 par URL présignée reste un parcours technique sans confirmation d’indexation dans la GED. |
| Recouvrement et contentieux | Le périmètre de consultation est repris dans les listes et les synthèses. Une promesse ou une action conserve son dossier d’origine lors d’une modification. Les contrôles de montant et le parcours jusqu’à l’événement juridique ont été éprouvés. | Une échéance prévue ne prouve pas un impayé. Le calcul du risque doit indiquer la couverture des observations CBS disponibles. |
| Reporting et consolidation | Les montants de crédit, de portefeuille et d’arriérés sont distingués par devise. Les prêts clôturés restent comptés dans les décaissements. Les promesses sont comptées dans les traitements différés. Le calcul en direct et les instantanés respectent la filiale et les droits du lecteur. | Le filtre produit porte sur les dossiers. Un client ou une opération après-vente autonome a sa propre population. La devise privilégiée du Groupe sert à ordonner les montants. |
| Notifications | La lecture des réglages, leur modification et la consultation du journal suivent leurs habilitations. Un accès refusé ne provisionne plus de réglages. Le suivi SLA utilise les mandats effectifs. | La remise effective des messages et la liste des destinataires institutionnels restent à vérifier avec la messagerie et les responsables de filiale. |
| Audit | Le journal Groupe suit la filiale sélectionnée. Les paramètres sensibles du connecteur sont écartés des nouveaux événements et masqués à la consultation des anciens. Le canal de décaissement reste traçable. | Les anciennes écritures sont préservées. L’accès direct à leurs sauvegardes relève des habilitations d’exploitation. |
| Socle commun et exploitation | Kubernetes dispose d’une sonde de vie du processus et d’une sonde distincte pour la disponibilité de la base, du cache et du stockage. Le navigateur isole ses données au changement de compte ou de filiale. | Les scripts de mise à jour et les configurations Compose ont été contrôlés localement. Un exercice de restauration sur l’infrastructure cible reste à réaliser. |

## Contrôles aux passages entre modules

| Passage | Donnée qui fait foi | Contrôle déterminant |
|---|---|---|
| Création du client → KYC → ouverture du dossier | Client identifié dans la filiale, par saisie ou recherche selon son paramétrage | Vérifier l’agence, l’identité requise et la décision KYC. Une importation ne vaut pas approbation KYC. |
| Produit → instruction → avis | Conditions applicables au dossier et analyse de référence | Contrôler les bornes du produit, conserver la référence d’analyse et appliquer le profil de configuration à sa date d’effet. |
| Avis → décision → mise en place | Étape active, délégation applicable, décision, revue finale et autorisation | Rapprocher le rôle, le mandat, le statut du dossier et l’identité de l'exécutant à chaque étape. |
| Mise en place → prêt → fiche et PDF | Conditions contractuelles et lignes d’échéance enregistrées pour le prêt | Vérifier le nombre, les dates, les montants et le canal choisi. Une nouvelle consultation de la fiche d’un prêt décaissé doit reprendre ces mêmes lignes. |
| Sûretés → après-vente → recouvrement | Propriétaire, engagements, agence et observations de solde | Conserver la propriété lors d’une reconduction et vérifier l’encours avant une dation intégrale. |
| Événement → indicateur → consolidation | Population autorisée, devise, statut, période et source de l’observation | Comparer une synthèse à la liste métier correspondante et distinguer les encours observés du calendrier prévisionnel. |

Pour l’analyse financière, les six parcours sont le salarié, l’indépendant individuel, les revenus mixtes, l’entreprise sur états financiers, l’entreprise aux comptes reconstitués et le groupement. L’examen du salarié porte sur les revenus récurrents et les engagements du ménage. Pour l’indépendant et l’activité reconstituée, il faut rapprocher ventes, charges et trésorerie. Pour les revenus mixtes, le principal risque est de compter deux fois un prélèvement de l’activité. Pour les entreprises sur états, il faut comparer les flux et le service de la dette sur la même période. Pour un groupement, la disponibilité des contributions des membres compte autant que leur somme. Les comptes saisonniers et les crédits à échéance unique exigent une comparaison datée avec la dernière échéance. [Analyse détaillée des parcours](45-analyse-parcours-octroi-2026-12-16.md) · [Tests de calcul financier](../backend/tests/test_financial_analysis_detail.py).

**Exemple de lecture du portefeuille.** Si deux crédits clôturés de 30 000 XOF et 60 EUR ont été décaissés, le compteur des décaissements vaut deux. Les montants restent 30 000 XOF et 60 EUR. Pour le suivi d’un prêt, le solde de l’échéancier local reprend les échéances restant à payer. Le PAR à plus de 30 jours utilise le capital des prêts observés dans le CBS à la date indiquée. Sa couverture doit accompagner le taux lorsqu’une partie du portefeuille manque.

## Paramètres et habilitations observés

La base locale a été ouverte en lecture seule et copiée en mémoire. Les 15 migrations manquantes au regard du code de travail ont été appliquées sur cette copie. Elle contient une filiale, 12 comptes, **25 rôles**, **12 circuits actifs** et deux connecteurs, dont un actif. La commande de couverture trouve un décideur sur chaque tranche des 12 circuits. Le catalogue applicatif définit 15 capacités métier.

**Écart reproduit au déploiement.** Après migration seule, 13 permissions du catalogue courant manquaient au rôle « Administrateur filiale ». Elles concernent la validation KYC, les comptes bancaires externes, les photos de visite et les observations de performance du prêt. La commande existante `sync_role_packs` les a rétablies sur la copie. Le diagnostic renforcé y relève alors zéro anomalie, zéro compte actif avec des permissions individuelles et zéro extension de droits sur les rôles standard. Le script de mise à jour Ubuntu comportait déjà cette synchronisation. Le Job Kubernetes l’exécute désormais après les migrations.

| Choix de contrôle | Valeur observée sur la copie | Conséquence pour la recette |
|---|---|---|
| Connexion CBS | Récupération client héritée en mode local. Décaissement historique simulé. | Tester en préproduction l’identité du client, les références du prêt et la reprise après interruption avec le connecteur réellement prévu. |
| Contrôle avant décaissement | La politique de base prévoit la revue finale et la revérification KYC. Le rôle d’exécution est « Opérations ». | Vérifier dans un dossier représentatif le profil effectivement appliqué, les pièces et l’autorisateur. La copie ne possède pas de politique de base crédit enregistrée propre à la filiale. |
| Séparation des fonctions | Les options de demande préalable, de double contrôle de la demande et de séparation autorisateur–exécutant sont désactivées dans les valeurs de base observées. | Faire approuver le niveau de séparation attendu, les exceptions éventuelles et les titulaires autorisés. |
| Portée des droits | Rôle, permission d’action et périmètre de données sont contrôlés séparément. Une délégation peut être limitée par produit, montant, agence et étape. | Vérifier les personnes physiques affectées en préproduction, les cumuls de rôles, les suppléances et les groupes de notification. |

**Changement de connecteur.** L’administrateur peut préparer la nouvelle connexion inactive, désactiver l’ancienne et activer la nouvelle. Si une installation historique a plusieurs connexions actives, le routage CBS est suspendu jusqu’au choix de la filiale et la saisie manuelle du client reste disponible. En cas de changement pendant une transmission de crédit, le journal permet de rapprocher l’envoi avant de confirmer la mise en place locale.

### Lecture opérationnelle des habilitations

| Fonction | Ce que la recette vérifie |
|---|---|
| Chargé d’affaires et analyste | L’accès au client et au dossier respecte le périmètre attribué. Les capacités d’instruction et de décision incompatibles sont repérées lors de l’affectation des groupes. |
| Décideur, comité et délégataire | Le groupe requis, l’étape active, le montant et la portée de la délégation déterminent l’éligibilité. La seule capacité « Administrateur filiale » ne permet plus de se substituer au comité Groupe. L’exception d’administration subsiste sur les étapes locales, avec les contrôles de séparation, de procès-verbal et de quorum applicables. |
| Administration crédit et opérations | La revue finale, l’autorisation et l’exécution sont des actes distincts. Le canal CBS ou local se configure par filiale. La règle imposant des personnes distinctes doit être activée selon la politique approuvée. |
| Juridique et recouvrement | La consultation, l’ajout de pièces et la modification d’une action restent rattachés à l’objet et au périmètre de l’agent. |
| Lecteur reporting, audit et administration | Le droit de consulter la synthèse donne accès aux agrégats. Les références nominatives des dossiers récents et les indicateurs du journal CBS exigent leurs permissions propres. La sélection d’une filiale s’applique également au journal d’audit. |

## Décisions à prendre avant généralisation

| Priorité | Sujet et responsable proposé | Critère d’acceptation |
|---|---|---|
| Haute | Séparation au décaissement · Direction crédit et contrôle interne | Sur un dossier représentatif, l’autorisateur et l’exécutant obéissent à la règle approuvée. Le cumul interdit est refusé par l’API. |
| Haute | Prêts locaux et remboursement · Opérations et comptabilité | Une référence de prêt relie un mouvement de caisse ou de CBS, son affectation et les échéances. Un rejet ou un doublon est identifiable avant publication d’un impayé. |
| Haute pour les opérations multidevises | Couverture des garanties et des cautions · Risques et finance | Choisir les devises autorisées, la date et la source du cours, ainsi que les décotes. Les montants historiques ambigus doivent pouvoir être rapprochés de leur pièce d’origine. |
| Avant activation du CBS réel | Échéanciers · Intégrateur et opérations | Comparer échéance unique, quotidien et bimensuel avec les écritures du CBS. Documenter si `nombreEcheance` représente les périodes contractuelles ou les règlements réels. Examiner les anciens prêts concernés avant toute régularisation. |
| Avant mise en service de l’infrastructure | Reprise et traçabilité · Exploitation | Sur une base de recette représentative, appliquer les migrations, vérifier les pièces, tester une restauration, contrôler les envois SMTP et le comportement des traitements différés. |

## Éléments de recette

| Vérification | Résultat |
|---|---|
| Services Django et API | 1 063 cas recensés dans la version de travail. Après reprises ciblées, 1 062 réussites et un cas réservé à PostgreSQL. Les identifiants individuels des rapports JUnit ont été comparés à la collecte pour éviter les doubles comptes. |
| Activation CBS concurrente | La recette SQLite couvre la destination unique, le refus d’un routage ambigu, la saisie manuelle et le changement de destination en cours d’envoi. Le test qui oppose deux transactions simultanées exige les verrous de ligne de PostgreSQL. |
| Interface avec API simulée | 75 scénarios réussis, dont le changement de filiale, le second facteur, la consultation d’un prêt décaissé et la bascule volontaire vers un autre connecteur. |
| Interface reliée à Django | 10 scénarios sur 10 réussis dans une même exécution sur base isolée. Ils couvrent notamment la création manuelle et par code CBS, le parcours KYC jusqu’à la formalisation, les droits GED, le recouvrement et le contentieux. La contrepartie CBS est simulée. |
| Compilation et schéma | L’interface de production compile. Le contrôle système Django passe. Les modèles et les migrations versionnées sont cohérents. |

Les essais couvrent les services Django, les API et les parcours navigateur. La base de travail, la préproduction et le CBS de l’établissement ont été préservés. Les essais de base de données ont utilisé SQLite. Les validations de concurrence PostgreSQL, de stockage S3 distant, de livraison SMTP et de déploiement en cluster requièrent les services cibles.

La recette de déploiement locale a passé 18 contrôles sur les scripts. Les trois configurations Compose pour un nom de domaine, une adresse IP en HTTP et une adresse IP avec TLS ont été validées. Le démon Docker local était indisponible pour un démarrage complet des conteneurs.

Pour comparer une autre installation, ces deux commandes s’exécutent depuis le répertoire `backend` dans l’environnement Django de la filiale. Elles lisent les données sans les modifier. La première distingue les permissions accordées directement aux personnes et les extensions ajoutées aux rôles standard. Le détail nominatif est destiné aux personnes chargées de la revue des habilitations.

```shell
python manage.py audit_business_configuration
python manage.py audit_decision_coverage
```

Les contrôles de régression détaillent les cas de reproduction, les données d’entrée et les résultats attendus. [Comptes et configuration](../backend/tests/test_governance_pipeline_review.py) · [Modes de création des clients](../backend/tests/test_client_creation_modes.py) · [Mise en place et CBS](../backend/tests/test_cbs_disbursement.py) · [Après-crédit et GED](../backend/tests/test_post_credit_pipeline.py) · [Périmètres du reporting, des notifications et de l’audit](../backend/tests/test_reporting_notification_scope.py) · [Parcours navigateur sur API isolée](../frontend/e2e-api/finflow.api.spec.ts).
