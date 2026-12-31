# FinFlow — recette PostgreSQL des corrections de cohérence

30 et 31 décembre 2026 · GitHub Actions · PostgreSQL 16 · Branche `main` · Commit testé `0bd0513`

**GitHub Actions confirme 1 360 scénarios distincts réussis, sans échec, erreur ni scénario ignoré.** Le job de recette s’est exécuté en une tentative, du 30 décembre 2026 à 23 h 35 min 10 s au 31 décembre à 00 h 00 min 51 s UTC, soit 25 min 41 s. [Exécution GitHub Actions](https://github.com/Bouma-J/FinFlowV3/actions/runs/52856279924) · [Commit testé](https://github.com/Bouma-J/FinFlowV3/commit/0bd0513a3da68bfdfdcdc6a34a6a3441325f5bc4)

| Suite | Scénarios réussis | Échecs | Erreurs | Ignorés |
|---|---:|---:|---:|---:|
| Application sur PostgreSQL avec stockage local | 1 338 | 0 | 0 | 0 |
| Dépôt et relecture sur deux MinIO avec PostgreSQL | 1 | 0 | 0 | 0 |
| Parcours navigateur sur PostgreSQL | 21 | 0 | 0 | 0 |
| **Total** | **1 360** | **0** | **0** | **0** |

Chaque ligne du CSV reprend l’identifiant, le résultat et la durée du scénario dans les rapports JUnit de cette exécution. Les exercices de restauration décrits plus bas ont été réalisés sur l’instance locale de recette. [Résultats détaillés par scénario](Resultats-coherence-credit-et-restauration-2026-12-29.csv) · [Archive des trois rapports JUnit](https://github.com/Bouma-J/FinFlowV3/actions/runs/52856279924/artifacts/18288868780)

## Crédit et après-vente

| Parcours | Résultat vérifié |
|---|---|
| Du KYC au décaissement | 35 parcours de l’API croisent sept objets de financement avec cinq profils (salarié, indépendant, mixte, entreprise et groupement). Chaque parcours vérifie le blocage avant validation KYC, la soumission de l’analyse, la décision, le visa et le capital du prêt enregistré. |
| Échéancier hebdomadaire historique | Sur 10 000 XOF à 12 % pendant 24 mois, les 104 rangs amortissent chacun du capital. Leur somme est de 10 000 XOF et le solde final est nul. |
| Dates reportées | Le prêt journalier conserve l’ordre des rangs. Lorsque le report ouvré fait coïncider deux échéances, elles portent la même date et conservent leurs numéros. Une ligne sans montant exigible ne crée pas d’impayé. |
| Contrat, fiche, PDF et prêt | Rapprochement des documents Word et Excel rendus avec les lignes enregistrées en dégressif, constant, in fine et remboursement unique. Sur 100 000 XOF à 12 % sur six mois en ACT/360, les intérêts sont de **3 563,00 XOF** en dégressif et de **6 066,67 XOF** en remboursement unique. Dans ce dernier cas, la seule échéance est le **29 juin 2027**. |
| Confirmation du décaissement | Le décaissement local écrit les échéances autorisées. En recette CBS, une confirmation concordante crée le prêt. Si les fonds sont confirmés et que le contrat historique diverge, FinFlow place la transmission en rapprochement et empêche la création du prêt. |
| Dation | Une dation sur un prêt actif bloque la restructuration et le passage en perte, y compris après la régularisation des arriérés ou en l’absence de dossier de recouvrement. Proposition, visa et comptabilisation sont contrôlés. La reprise dépend de l’état de la dation et du rapprochement. |
| Restructuration et radiation | Une ancienne proposition incohérente est bloquée avant le remplacement de l’échéancier. Les échéances à montant nul du réaménagement in fine sont soldées. Une radiation sans encaissement laisse inchangé le compteur des prêts soldés au CBS. |
| Recouvrement et garanties | Un impayé de **125,75 EUR** dans une filiale XOF conserve sa devise dans la liste, la fiche, le suivi, le courriel de recette et le CSV. Les garanties sont présentées par devise d’expertise. Les échéances impayées et le capital exposé à plus de 30 jours sont identifiés séparément. |
| Habilitations Groupe | Un lecteur Groupe ayant le droit de consulter le tableau de bord accède à la consolidation depuis le menu et depuis l’ancienne adresse. Les écrans de stockage et de sauvegarde conservent leurs habilitations propres. Le compte de filiale testé ne peut pas consulter la consolidation. |

## Pièces et reprise

- **Reclassement.** La commande vérifie les octets avant de déplacer les liens. Pour un dossier dont la preuve reste identique, elle conserve l’auteur, la date, le contenu de la revue et le visa. Une divergence documentaire préexistante demeure bloquante après migration et après un second passage de la commande.
- **Inventaire.** La vérification rapproche les références de la base avec les objets de leur destination. Elle couvre 46 champs fichier sur 20 modèles ainsi que les références conservées dans les décisions. Une pièce présente uniquement dans le mauvais bucket et une destination NAS manquante ont fait échouer l’exercice comme prévu.
- **Restauration.** Une archive chiffrée a été restaurée sur PostgreSQL et deux services MinIO distincts avec des noms de buckets différents de ceux de l’archive. Le contrôle de santé a renvoyé HTTP 200 en HTTPS avec `ready=true`. Un compte disposant du droit de lecture GED a téléchargé deux pièces de même clé via l’API et leurs URL présignées. Leurs empreintes correspondent aux originaux. Les deux demandes anonymes ont reçu HTTP 401.
- **Changement de cible.** Un second exercice a restauré les données dans une base et sous un rôle portant chacun un nouveau nom. L’ancienne base a conservé son enregistrement témoin. Deux buckets de même nom, hébergés sur deux MinIO distincts, ont restitué les deux pièces attendues. La configuration qui aurait envoyé les deux destinations vers le même bucket physique a été refusée avant le remplacement de la base.
- **Support de cet exercice.** L’archive était sur disque local et les deux services MinIO utilisaient des volumes Docker distincts. La nouvelle recette couvre le routage logique serveur/NAS. L’exercice antérieur de restauration depuis un partage SMB 3.1.1 est documenté séparément. [Recette disque et SMB](Recette-restauration-sauvegardes.md)

## Reprise des dossiers existants

La correction logicielle ne modifie pas d’office les actes signés ni les échéances déjà comptabilisées. Pour établir la liste de travail d’une filiale, les deux inventaires suivants peuvent être lancés en lecture seule.

```bash
python manage.py audit_credit_history --tenant CODE_FILIALE --details
python manage.py review_signed_credit_schedules --tenant CODE_FILIALE
```

Le premier inventaire signale notamment les lignes de prêt négatives, les totaux incohérents et les dates inversées. Le deuxième compare les variables contractuelles mémorisées aux conditions du dossier ou du prêt. Un scan signé ou une clause rédigée en texte libre requiert une lecture humaine. Le reclassement documentaire en simulation signale également les dossiers dont la preuve de contrôle final doit être revue.

Les tests CBS ont utilisé des réponses bancaires de recette. Le rapprochement avec le CBS de la filiale et le décompte d’éventuels dossiers réels à reprendre nécessitent l’environnement de préproduction.

## Recette locale des 29 et 30 décembre 2026

La suite applicative sur PostgreSQL 16.14 a terminé en **12 min 43 s**, avec **1 338 tests réussis et une exclusion conditionnelle**. Le scénario exclu exige deux magasins MinIO. Il a été exécuté avec ces deux magasins et a réussi, de même que les deux variantes du reclassement d’un dossier déjà visé. Le total applicatif est donc de **1 339 scénarios distincts vérifiés**. Un passage ciblé supplémentaire de 49 tests sur les contrats et le décaissement CBS est également au vert.

Les migrations Django sont cohérentes avec les modèles et la compilation de l’interface de production réussit. Les épreuves de restauration et les relances de cas déjà comptés sont présentées à part pour éviter de gonfler les totaux.

La dernière exécution navigateur sur une base PostgreSQL neuve et deux MinIO a terminé avec **21 réussites sur 21 en 13 min 12 s**, en une seule exécution, sans scénario ignoré. Elle inclut l’administration, la création du client, l’octroi, la GED, le recouvrement, la mainlevée, la dation et le contentieux. Le test de changement de disque exerce la demande et la lecture du résultat par l’interface avec un agent simulé. Les tests de lecture et d’écriture de pièces sur les deux MinIO utilisent des objets réels.

Deux répertoires temporaires Windows de l’exercice de restauration restent hors du dépôt. Le contrôle automatique du poste a refusé leur suppression récursive.
