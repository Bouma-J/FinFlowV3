# FinFlow · Recette des corrections du module crédit

## Périmètre

Cette recette porte sur la copie de travail locale. Les essais utilisent des clients fictifs, des fichiers de test et des réponses CBS simulées. La correspondance des messages avec les mouvements de la banque reste à valider sur le CBS de recette de la filiale.

## Parcours et contrôles

| Parcours | Intervenants et paramètres | Comportement contrôlé |
|---|---|---|
| Sélection et KYC | Chargé d’affaire, filiale en recherche CBS ou en saisie manuelle | Le KYC est validé localement. L’inactivité du client suspend un nouveau crédit à la sélection, à la soumission, à l’approbation et à la mise en place. L’historique reste consultable. |
| Analyse financière | Salarié, indépendant, profil mixte, entreprise et groupement | Les activités complémentaires incomplètes restent saisissables en brouillon. Zéro est un montant explicite. Une activité déficitaire garde sa perte. Pour la campagne et la création, la validation continue de suivre le prévisionnel applicable. |
| Instruction | Chargé d’affaires et décideur distinct | Chaque profil est exercé pour la consommation, le fonds de roulement, la trésorerie, le stock, l’équipement, l’immobilier et les autres besoins. Pour l’équipement et l’immobilier, chaque mois civil figure dans la projection, même sans échéance. |
| Documents et export | Déposant, vérificateur et lecteur, preuve requise, option de visa indépendant | La reprise réutilise l’identifiant du dossier. Le remplacement conserve l’historique, réinitialise le visa de la nouvelle version et met à jour la pièce courante. La GED et l’export identifient le même justificatif. Le lecteur reste en consultation. |
| Décision | Décideur du circuit, délégataire, comité, agence et filiale | Le produit prime sur une tranche générique. Les conflits de priorité sont signalés. Le rejet exige un motif codifié actif. Si le décideur rejette malgré son avis favorable, sa justification spécifique figure dans la chronologie et le PDF. Une preuve obligatoire est contrôlée lors de la levée de réserve et de sa validation. Les notifications contenant des données client suivent le périmètre du dossier. |
| Contrats et sûretés | Crédit, juridique, contrôle des signatures, sûretés actives | L’accord conserve la version des contrats exigibles. Le tableau des garanties distingue estimation, décote, créances prioritaires, frais et couverture retenue. L’accès au cumul de la caution dépend des droits et du périmètre de lecture. |
| Autorisation et exécution | Administration crédit et opérations, canaux local, simulé ou CBS | Un reçu technique CBS laisse le dossier en attente. La confirmation du versement crée le prêt et ses échéances une seule fois. Un refus ou des retours contradictoires font l’objet d’un traitement distinct. La date de première échéance doit être postérieure à la mise à disposition. |
| Rapprochement | Agent habilité différent de l’exécutant, justificatif vérifié par une autre personne | Le dossier conserve la référence bancaire, la conclusion et la preuve du rapprochement. La reprise des données anciennes distingue les opérations locales des transmissions CBS dont le versement reste à confirmer. |
| Administration | Profil de configuration et droit de lecture du dossier exemple | Avant publication, la simulation affiche le circuit, les rôles des étapes, les exigences KYC, la liste de pièces du produit, le canal, le service d’exécution et les règles de séparation. |

## Points à connaître lors de la mise à jour

- Les dossiers déjà approuvés dont le catalogue contractuel historique est inconnu reçoivent une référence datée au catalogue de reprise. Une version antérieure ne peut pas être déduite de la configuration actuelle.
- Pour les anciennes pièces, le diagnostic de déploiement indique les rapprochements GED à effectuer. La commande `python manage.py reconcile_credit_documents --apply` applique les corrections après contrôle des écarts.
- Les anciens zéros enregistrés dans les charges de l’activité principale sont conservés. Les nouvelles données permettent de distinguer le champ vide du zéro déclaré.
- Pour un crédit à paiement unique au terme, la transmission CBS exige que la filiale ait confirmé la convention sur le nombre de périodes de son connecteur. La recette bancaire doit comparer la date finale, le nombre de paiements et le montant attendu.
- Une autorisation antérieure qui ne conserve pas de calendrier doit être renouvelée. L’écran d’autorisation permet de contrôler la date d’effet, la première échéance, la dernière et le nombre de paiements.
- Pour la recette avec la banque, suivre la même référence depuis la demande jusqu’au relevé du CBS. Vérifier qu’un accusé de réception seul laisse l’encours en attente, qu’un refus ne crée aucune échéance et qu’une confirmation reçue deux fois produit un seul prêt. Pour les anciens prêts à rapprocher, contrôler le montant, la devise, la date de valeur et les échéances sur la pièce bancaire avant de les réintégrer au suivi.

## Résultats de la recette

| Exécution | Résultat |
|---|---|
| Tests transversaux de l’API sur SQLite | 722 réussites, un test de concurrence réservé à PostgreSQL. Les contrôles couvrent les paramètres, les profils, les décisions, les droits, les pièces, les contrats, l’exposition, la mise en place et le suivi du prêt. |
| Correspondances et échanges CBS | 64 tests réussis sur les correspondances entre produits, les contrôles du connecteur et le traitement des dossiers. |
| Montant de l’ordre bancaire | Si le montant accordé diffère du montant demandé, le connecteur transmet le montant accordé. Une modification après la réservation suspend l’envoi. |
| Concurrence sur PostgreSQL 16.16 | 7 tests réussis sur une base migrée. Avec deux demandes de décaissement simultanées et une confirmation bancaire simulée reçue avant la fin du premier envoi, FinFlow enregistre une seule transmission, un seul prêt et 12 échéances. L’accusé technique tardif conserve le versement confirmé. |
| Navigateur et API locale | Les cinq scénarios ont abouti. Le lecteur GED a consulté les pièces et le serveur a refusé sa tentative de vérification (HTTP 403). |
| Rejet divergent dans le navigateur | Le décideur a pu rejeter après un avis favorable en indiquant un motif actif et une justification distincte. Les contrôles API, historique et PDF associés ont réussi. |
| Circuits, rôles et notifications | 80 tests de régression réussis sur les circuits, les décisions, les réserves, les notifications, les parcours de crédit et le périmètre des tâches attribuées. |
| Reprise documentaire dans le navigateur | Après l’échec d’un dépôt, la reprise ajoute la pièce manquante au premier dossier. |
| Matrice crédit et rapprochement bancaire | Les 35 combinaisons profil et objet atteignent le prêt simulé. Un rapprochement concordant est accepté. Un écart de montant, de devise, de référence déjà connue, de date de valeur ou d’échéancier suspend la confirmation et préserve les conditions du prêt. |
| Contrôle de cohérence Django | Aucun changement de modèle en attente de migration et aucun problème signalé par le contrôle du projet. |
| Interface | La compilation TypeScript et la construction de la version de distribution ont réussi. |

Les essais ciblés et les lots transversaux partagent des scénarios. Leurs effectifs sont indiqués par exécution.
