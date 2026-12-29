# FinFlow — Recette bancaire et microfinance sur PostgreSQL

29 décembre 2026 · GitHub Actions · Branche `main` · PostgreSQL 16

## Décision proposée

Les corrections sont destinées à la recette de préproduction. Les données des essais sont fictives. Les contrôles du CBS s’appuient sur des réponses de recette et les rapprochements comptables sur des pièces et références d’essai. La certification de l’interface de la filiale, des écritures réelles et des règles applicables à son agrément reste du ressort des équipes habilitées.

**Les 1 269 tests ont réussi après la correction des erreurs HTTP 429.** La recette a porté sur le commit `231ff22` de la branche `main`. GitHub Actions l’a exécutée le 29 décembre 2026 de 10 h 55 min 49 s à 11 h 13 min 56 s UTC, en une seule tentative. [Commit testé](https://github.com/Bouma-J/FinFlowV3/commit/231ff22d33e75398bf4ed20e96f24dde64b40fdf) · [Exécution GitHub Actions](https://github.com/Bouma-J/FinFlowV3/actions/runs/52505531581)

| Périmètre | Réussis | Échecs | Erreurs | Ignorés |
|---|---:|---:|---:|---:|
| Application sur PostgreSQL | 1 254 | 0 | 0 | 0 |
| Navigateur avec l’API et PostgreSQL | 15 | 0 | 0 | 0 |
| **Total** | **1 269** | **0** | **0** | **0** |

Le relevé contient une ligne par test, avec son identifiant, son résultat, sa durée mesurée en secondes et le lien vers l’exécution. Les 1 269 lignes ont été vérifiées une à une dans les deux rapports JUnit. Les essais locaux complémentaires d’écrans à API simulée et de restauration sont comptés à part. [Relevé détaillé ouvrable dans Excel](Resultats-recette-PostgreSQL.csv) · [Archive des deux rapports JUnit](https://github.com/Bouma-J/FinFlowV3/actions/runs/52505531581/artifacts/18139945364)

## Vérification des quatre parcours touchés par les erreurs HTTP 429

Lors de la recette précédente, plusieurs scénarios exécutés à la suite cumulaient leurs appels API et leurs connexions dans les mêmes compteurs de limitation de débit. Chaque scénario navigateur démarre désormais son propre serveur de recette. Les seuils habituels s’appliquent à tous les appels et à toutes les connexions du scénario. [Exécution ayant révélé les erreurs](https://github.com/Bouma-J/FinFlowV3/actions/runs/52501774929) · [Correction appliquée](https://github.com/Bouma-J/FinFlowV3/commit/231ff22d33e75398bf4ed20e96f24dde64b40fdf)

| Parcours | Vérification effectuée dans le navigateur | Résultat | Durée |
|---|---|---|---:|
| Publication d’une configuration | Publier la configuration et vérifier son application au dossier suivant. | Réussi | 12,435 s |
| Recouvrement | Ouvrir le dossier et vérifier l’enregistrement d’une relance et d’une promesse de paiement. | Réussi | 6,538 s |
| Dation en paiement | Vérifier le solde du prêt sélectionné, créer le bien et soumettre la demande. | Réussi | 7,761 s |
| Contentieux | Créer le contentieux depuis le recouvrement et vérifier que l’événement juridique est conservé. | Réussi | 6,743 s |

Sur l’ensemble des 15 parcours navigateur, le journal d’exécution contient **935 réponses HTTP, dont aucune réponse 429**. La vérification des migrations et la compilation de l’interface ont également réussi. [Journal GitHub Actions](https://github.com/Bouma-J/FinFlowV3/actions/runs/52505531581/job/162438055182)

## Résultats par parcours

| Parcours | Résultat et condition de décision | Preuve reproductible |
|---|---|---|
| Capacité de remboursement | Six profils exercés, salarié, indépendant, mixte, groupement, entreprise sur états et entreprise à comptes reconstitués. Un encours actif de 150 000 sans échéance laisse la capacité et le score indéterminés. Un versement de 1 200 par semaine donne 5 200 par mois. L’engagement soldé est exclu. Le différé exige un justificatif, un montant et une date. Le plan doit couvrir l’échéance externe et le service du nouveau prêt. | [Tests de capacité](../../backend/tests/test_external_service_capacity.py) |
| Garanties et engagements en devises | L’unité de la valeur retenue, des inscriptions, des frais et du plafond est conservée ou signalée comme inconnue. La valeur faciale d’une sûreté XOF ne couvre pas automatiquement une créance EUR. L’impayé et la dation sont rattachés au prêt et à la devise concernés. | [Tests en devises](../../backend/tests/test_currency_journeys.py) |
| Dation et cession | Pour un encours client de 85 000 EUR, le prêt visé représente 10 000 EUR et la dation retient ces 10 000 EUR. Une réponse concernant l’autre prêt bloque la clôture. Deux demandes simultanées sur le même prêt ne peuvent engager la même créance. Une nouvelle dation exige un résiduel individuellement rapproché. Le transfert de propriété, l’entrée d’actif, l’extinction de la dette, la vente et la restitution éventuelle ont leurs propres preuves. | [Règlement de la dation](../../backend/tests/test_dation_sale_register.py) |
| Reprise d’un portefeuille CBS | FinFlow conserve le sort de chaque ligne, y compris une ligne à corriger ou un doublon. Une agence non identifiée et des conditions manquantes restent à rapprocher. La reprise historique est séparée des décaissements de la période. | [Tests de reprise](../../backend/tests/test_cbs_portfolio_import.py) |
| Mise en place CBS | Une réponse ambiguë ou un numéro de contrat seul laisse le mouvement en rapprochement. Le contrôle du net, des frais et des échéances s’appuie sur les conditions retenues et sur une preuve indépendante. Les retours répétés et concurrents sont exercés. | [Décaissement](../../backend/tests/test_cbs_disbursement.py) · [Concurrence](../../backend/tests/test_concurrent_cbs_disbursement.py) |
| Mise en place locale | Le prêt local distingue sa situation opérationnelle du versement rapproché. Le comptable retrouve référence du mouvement, date de valeur, devise, net et frais. Les relevés ultérieurs rattachent les encaissements aux échéances sans double imputation. | [Relevé et imputation](../../backend/tests/test_local_statement_journey.py) |
| Restructuration | Proposition, rejet, annulation et visa sont exercés sur PostgreSQL. Le capital à réaménager est recontrôlé. L’autorisation interne et le rapprochement de l’exécution restent distincts. Le calendrier tient compte du mécanisme du prêt, y compris le remboursement au terme. | [Décisions de recouvrement](../../backend/tests/test_restructure_writeoff_decision.py) · [Écritures](../../backend/tests/test_financial_postings.py) |
| Passage en perte | L’autorisation, la comptabilisation sur justificatif, la récupération postérieure et la remise de dette par acte signé sont distinguées. Pour 12 000 XOF radiés, 3 000 XOF remis et 2 000 XOF encaissés, le capital restant exigible est de 7 000 XOF. Le registre et l’arrêté conservent ces quatre montants. Une décision historique sans écriture vérifiée reste identifiable. | [Écritures et récupérations](../../backend/tests/test_financial_postings.py) · [Remise juridique et concurrence](../../backend/tests/test_legal_releases.py) · [Arrêté](../../backend/tests/test_portfolio_close.py) |
| Client et conformité | La référence client confirmée est unique dans la filiale. Les doublons historiques sont conservés pour revue. Le registre date et documente membres, bénéficiaires, filtrage et événements BIC. Le lien de consultation d’une pièce KYC est rattaché à un utilisateur dont les droits sont revérifiés. | [Entrée en relation](../../backend/tests/test_client_creation_modes.py) · [Contrôles KYC](../../backend/apps/clients/registry.py) |
| Offre, contrat et preuve | Les coûts réels et le calcul tarifaire réglementé sont distingués. La remise de l’offre est traçable. La date figurant sur l’acte est enregistrée séparément de la réception. Un mandat valable le jour de la signature peut être reconnu après son expiration. Une pièce utilisée dans une opération, une décision ou sous gel conserve son original. | [Versions des contrats](../../backend/tests/test_contract_versions.py) · [Conservation](../../backend/tests/test_banking_evidence_retention.py) |
| Pilotage et administration | L’arrêté distingue les sources, les situations manquantes, la balance et les écritures de perte. Les concentrations utilisent le capital observé dans la devise de l’arrêté. L’appartenance à plusieurs groupes ne multiplie pas l’encours total. Les pouvoirs financiers et le routage CBS sensibles font l’objet d’un visa distinct. La revue des habilitations conserve son périmètre et sa prochaine échéance. | [Arrêtés](../../backend/tests/test_portfolio_close.py) · [Habilitations](../../backend/tests/test_independent_configuration_review.py) |
| Réclamations et relances | Le registre suit récépissé, échéance, réponse, recours et clôture selon une politique de filiale publiée. Pour les relances SMS confiées à un prestataire, la remise et le retour du prestataire sont deux événements distincts. | [Service clientèle](../../backend/apps/customer_care) · [Notifications](../../backend/apps/notifications) |

Les scénarios de détail couvrent également la [preuve du versement local](../../backend/tests/test_local_funding.py), le [registre de dation](../../backend/tests/test_dation_sale_register.py), la [remise de l’offre et le taux effectif](../../backend/tests/test_regulated_offer.py), le [registre client](../../backend/tests/test_client_identity_register.py), les [réclamations](../../backend/tests/test_complaints.py) et la [remise des SMS au prestataire](../../backend/tests/test_sms_handoff.py).

La [matrice de bout en bout](../../backend/tests/test_credit_audit_journeys.py) croise cinq clientèles avec sept objets de financement, soit 35 dossiers du KYC à la mise en place avec les acteurs d’agence. Les deux méthodes d’analyse d’une entreprise, sur états financiers et sur comptes reconstitués, sont exercées séparément dans les six profils de capacité. Les parcours navigateur utilisent l’interface, les habilitations et l’API de FinFlow sur une base PostgreSQL dédiée. Le scénario de dation reçoit deux prêts distincts du même client par une interface HTTP de recette.

Les parcours navigateur couvrent également la création client manuelle ou par code CBS, les deux modes MFA, la reprise d’une saisie avec pièce jointe, les habilitations, le renouvellement documentaire et la mainlevée. [Configuration de la recette](../../.github/workflows/postgres-recipe.yml)

## Reprise des dossiers existants

Après migration d’une copie de préproduction, la commande `python manage.py audit_credit_history --tenant CODE --details` inventorie les dossiers à examiner. Traiter les anomalies avec les gestionnaires du portefeuille, le CBS et la comptabilité. Conserver les références d’écriture et les conditions signées. La disponibilité d’un nouveau champ ne prouve ni une devise historique, ni une date de signature, ni une radiation comptabilisée.

**Exercice local de restauration.** Un dossier fictif, son document GED, son contrat généré et son exemplaire signé ont été restaurés dans une autre base PostgreSQL 16.16. La copie binaire portait sur huit tables, avec rattachement du document au type de dossier par sa clé métier dans le schéma de destination. Les trois PDF restaurés ont été ouverts, leurs trois empreintes comparées aux originaux et les dates de l’acte et du dépôt vérifiées, jusqu’à la microseconde pour l’horodatage. Le volume de cet essai et le stockage local ne permettent pas d’en déduire un délai de reprise de la filiale.

## Conditions de réception par la filiale

1. **Crédit et risques** rapprochent un échantillon anonymisé des six profils avec la fiche d’analyse, le contrat, la décision et le PDF. Ils valident les seuils, les délégations et la portée de la solidarité de groupe.
2. **Opérations et intégration** confirment sur le CBS de préproduction les codes d’agence, l’unité monétaire, la périodicité, les frais, le montant net, l’échéancier et le rejeu d’une référence déjà traitée.
3. **Finance et recouvrement** établissent un arrêté parallèle par devise sur une période complète et remontent du chiffre publié à la pièce, à l’écriture et à son valideur. Ils qualifient les anciennes pertes et les dations dont l’exécution comptable reste à justifier.
4. **Conformité, juridique et service clientèle** approuvent le profil d’agrément, la convention tarifaire, les habilitations BIC, les délais de réclamation, les durées de conservation et le canal de remise au prestataire.
5. **Exploitation et contrôle permanent** mesurent la restauration hors site sur un volume représentatif, valident la procédure d’urgence des comptes Groupe et rapprochent les comptes techniques de la matrice d’habilitations.

Le suivi des concentrations porte sur les prêts de la filiale, la devise de l’arrêté et le capital observé. Un état prudentiel sur fonds propres, les parties liées à l’établissement, les engagements hors bilan et la consolidation entre filiales demandent des sources et des règles supplémentaires. Les contre-valeurs multidevises nécessitent également une convention de change approuvée. Les données de recette permettent d’exercer le suivi des notes initiales et des dérogations. La calibration d’un score exige un historique réel suffisamment couvert.

Pour les doublons d’identité, la livraison couvre la détection et le blocage pour rapprochement. La fusion de fiches avec transfert des contrats, pièces et historiques doit encore faire l’objet d’une procédure validée. La collecte de terrain hors connexion et le financement à tirages multiples restent des chantiers produits à qualifier avec les agences qui les pratiqueront.
