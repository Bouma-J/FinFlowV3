# Recette du module crédit · 14 décembre 2026

## Contre-recette du 16 décembre 2026

**Résultat.** Sur les 861 tests backend recensés, 858 réussissent et trois échouent sur la capacité en création. La campagne complète de 858 tests comptait 855 réussites. Les trois scénarios ajoutés ensuite ont réussi lors des contre-recettes ciblées. Les 63 tests navigateur avec réponses simulées réussissent. Les neuf scénarios navigateur connectés à Django réussissent lors de deux exécutions sur des bases de démonstration distinctes. La compilation de production du frontend réussit.

| Étape | Correction | Contrôle effectué |
|---|---|---|
| Sélection du client | La fiche de crédit reste utilisable si la réponse de l’historique client est incomplète. Un message indique que la vérification a échoué. | Création et modification d’un brouillon dans le navigateur. |
| KYC | Une filiale peut exiger un visa indépendant. La fiche conserve le préparateur, le signataire et la date du visa. Une modification des données d’identité remet le visa en attente. | Essais API avec trois acteurs, y compris le refus d’auto-validation. La contre-recette couvre aussi l’import d’une identité validée par le CBS et la modification du conjoint depuis le dossier de crédit. |
| Montage et soumission | Le brouillon accepte un type de besoin vide. Le contrôle de préparation indique le champ à compléter et la soumission refuse de démarrer le circuit tant que ce champ manque. | Le scénario API relit le statut du brouillon, vérifie l’absence de tâche, complète le besoin puis soumet le même dossier. |
| Analyse financière | La restitution indique quelle base détermine la capacité. Le contrôle avant soumission utilise la pondération applicable au dossier, y compris une règle propre au produit. | Un scénario accepte une capacité avec la pondération de la filiale puis la refuse quand le produit exclut ce revenu du calcul. |
| Décision | Depuis un dossier, la recherche porte sur les tâches en attente de cet utilisateur pour ce dossier. | Dans le navigateur connecté à Django, l’analyste transmet son avis puis le chef d’agence approuve le même dossier. L’API restitue le statut approuvé. Les tests du filtre couvrent aussi un mandat délégué et un dossier sans tâche. |
| Prêt et recouvrement | La lecture du CBS distingue prêt ouvert à jour, échéance impayée, paiement partiel, prêt soldé et information insuffisante. Une régularisation du recouvrement conserve le statut du prêt ouvert. | Les 50 contrôles ciblés de situation et de recouvrement passent avec des données locales. |

**Arbitrage de la direction crédit.** Pour une création avec 200 000 d’entrées et 50 000 de sorties mensuelles, le moteur retient 150 000 avant les éventuelles charges du ménage et dettes existantes. Trois scénarios historiques attendent zéro en l’absence d’activité passée, 20 000 de surplus mensuel de campagne ou 300 000 de revenu d’activité reconstitué. La règle à approuver concerne le revenu admissible en création, en particulier lorsqu’une campagne est également renseignée.

**Périmètre.** Les 35 combinaisons de profils et d’objets aboutissent jusqu’au prêt et à son échéancier en local avec un CBS simulé. Le rapprochement comptable avec le CBS de la filiale reste à réaliser. Le visa KYC indépendant est facultatif par défaut. Son activation suppose d’appliquer la migration client et d’habiliter les signataires retenus par la filiale.

## Avis initial du 14 décembre

Je recommande de poursuivre la recette métier et de différer le feu vert de production. Un chargé d’affaires peut instruire un dossier, un chef d’agence le décider et les opérations créer le prêt local après autorisation. Les réserves les plus importantes portent sur la décision de capacité en création d’activité et sur la restitution du solde et des impayés après mise en place. Dans les deux cas, le résultat peut changer une décision métier.

## Conditions de la campagne

Version de base `2c245c1`, avec les modifications locales présentes le 14 décembre, y compris le correctif CBS en cours. La suite Django utilise SQLite, les scénarios navigateur utilisent Edge/Playwright. Une suite utilise des réponses API simulées et la seconde démarre Django et Vite sur une base de démonstration temporaire. La compilation de production du frontend a réussi.

| Campagne initiale | Réussis | Échoués | Ce que le résultat établit |
|---|---:|---:|---|
| Backend complet préexistant | 810 | 4 | Services, API, règles, droits et intégrations simulées |
| Navigateur avec réponses simulées | 54 | 8 | Rendu et interactions sur les jeux de données des tests |
| Navigateur avec API Django locale | 8 | 1 | Persistance, navigation et changement de rôle sur le jeu de démonstration |
| Contrôles complémentaires initiaux | 6 | 4 | Cinq parcours nominatifs et cinq contrôles de situation de prêt |

Le CBS de recette distant, le mouvement comptable, la concurrence sur PostgreSQL et les politiques effectivement publiées dans chaque filiale restent hors de la preuve apportée par cette campagne. Le rapport d’octobre documente un précédent échange distant et ses limites. [Recette CBS du 21 octobre](43-audit-complet-pipeline-credit-2026-10-21.md)

## Du client au prêt

**35 parcours complets sur 35 aboutissent.** Chaque ligne ci-dessous a été exécutée avec chacun des sept objets dans une base de test et avec des données compatibles. Les sept objets sont consommation, fonds de roulement, trésorerie, stock, équipement, immobilier et autre. Ces combinaisons testent le logiciel dans la configuration de recette. L’éligibilité commerciale de chaque combinaison dépend du catalogue de la filiale.

| Profil du dossier | Objets conduits jusqu’au prêt et au contrôle du capital |
|---|---:|
| Particulier salarié | 7 / 7 |
| Particulier avec salaire et activité | 7 / 7 |
| Indépendant | 7 / 7 |
| Entreprise | 7 / 7 |
| Groupement | 7 / 7 |

Chaque essai inclut une soumission refusée avant validation du KYC, suivie d’une soumission acceptée, d’une décision et d’une mise en place simulée auprès du CBS. Deux essais de service complémentaires réussissent. Un rejet motivé maintient le dossier rejeté et interdit sa resoumission directe. Un retour motivé permet un nouveau passage en approbation avec une seule tâche en attente. Aucun prêt n’existe au moment du rejet ou du retour. Les options de contrat, de garanties, de réserves et de comité sont exercées séparément par la suite backend. [Scénarios complémentaires](../backend/tests/test_credit_audit_journeys.py)

| Étape | Observation | Avis métier |
|---|---|---|
| 1. Rechercher et sélectionner | Avec l’API réelle locale, le navigateur retrouve le client par référence, sélectionne le produit et relit le brouillon avec les identifiants attendus. La recette API complémentaire crée et retrouve chaque type de client. | Le rattachement du client au dossier est démontré. La recherche porte aussi sur des identifiants CBS. |
| 2. Constituer et valider le KYC | Avec la politique par défaut, un KYC en attente permet le brouillon et bloque la soumission. Dans nos cinq parcours, le chargé d’affaires valide le KYC puis poursuit son propre dossier. Les tests dédiés vérifient également pièces et champs exigés, date serveur, péremption du justificatif du dirigeant et exigences propres au produit. | La distinction brouillon/soumission est cohérente. Si une filiale attend un visa KYC indépendant, elle doit faire valider cette répartition des responsabilités. |
| 3. Monter le dossier | Le montant demandé, la durée, le client et le produit sont relus en base. La soumission contrôle le produit actif, ses bornes, l’analyse de référence, le KYC et la politique applicable. Le gel de configuration conserve les règles utilisées pour ce dossier. | Les contrôles à la soumission permettent de préparer un dossier incomplet sans l’envoyer en décision. Le défaut autorise la visite facultative, la couverture en alerte et l’instruction d’un avis défavorable. Un avis analysé par un décideur représente une étape distincte de l’accord. |
| 4. Analyser | Les 16 tests de recevabilité de l’analyse et les 61 tests de détail passent. Les tests de calcul et de restitution révèlent trois écarts de capacité, détaillés ci-dessous. | Les calculs de base et les conditions de soumission ont des preuves distinctes. La réussite de la soumission ne suffit pas à valider le choix de la bonne base financière. |
| 5. Soumettre et décider | Les 7 tests de workflow, 4 de sélection de circuit, 12 de couverture décisionnelle et 4 de comité passent. Ils couvrent notamment l’auto-validation, la réserve bloquante, la délégation, les circuits à seuils et le procès-verbal. Dans le navigateur avec Django, la soumission aboutit et la tâche consultative arrive dans la file de l’analyste. Le scénario s’arrête à l’ouverture de la décision. | Une décision par un chef d’agence est démontrée par l’API. Le passage analyste → chef sur l’écran utilisé en agence reste à valider. |
| 6. Revoir, autoriser, exécuter | Les contrôles de gouvernance couvrent contrat, signature, pièces vérifiées, expiration de l’accord, quorum et invalidation d’une revue. Dans nos scénarios, l’administration crédit effectue la revue par API et autorise via le service métier, puis un utilisateur opérations exécute par API. | La séparation des acteurs est testable. Le niveau de séparation, les pièces et les garanties effectivement obligatoires dépendent de la politique publiée. |
| 7. Créer le prêt et son échéancier | Pour un accord de 100 000 sur 12 mois, la recette contrôle un appel de mise en place, le prêt actif et la somme du capital des échéances égale au principal. Les 8 tests de simulation et les 10 tests d’intégration de décaissement passent, dont des refus CBS et des callbacks simulés. | La création locale est démontrée. La date de valeur, les frais et la confirmation du mouvement distant nécessitent un rapprochement sur le CBS de la filiale. |
| 8. Consulter le prêt après déblocage | Quatre contrôles complémentaires échouent sur des données synthétiques simples. | Ces écarts touchent la lecture de l’encours et le recouvrement. Une décision de mainlevée ou de clôture qui dépend du solde doit attendre la correction et la contre-recette. |

## Analyse financière par parcours

| Parcours | Épreuve et résultat |
|---|---|
| Salarié | Le salaire et les charges du ménage alimentent la capacité. Le scénario de séparation des données du ménage et des autres activités passe. Le parcours complet salarié aboutit dans la série initiale. |
| Salarié avec activité / profil mixte | Le test compare les deux formes de saisie et retrouve le même résultat pondéré. La soumission exige une justification de revenu pour les composantes actives. |
| Indépendant et campagne | Le parcours ordinaire aboutit. Lorsqu’une création d’activité est également déclarée dans le scénario de campagne, le test attend 300 000 de capacité avant ouverture de la campagne et obtient 150 000. L’assertion arrête ce scénario avant sa seconde partie. |
| Entreprise avec comptes reconstitués | Le scénario conserve les montants saisis et les distingue des ventes ou marges reconstituées. Le test dédié passe. |
| Entreprise avec états financiers, campagne et création | Les états alimentent les rubriques comptables et la campagne donne bien 20 000 de surplus mensuel. La capacité finale vaut 150 000, contre 20 000 attendus. Dans un autre cas de création sans chiffre d’affaires historique, la capacité vaut 150 000 contre zéro attendu. |
| Groupement, avec ou sans activité commune | Les tests exercent cotisations, charges, activité et membres, puis changent la base de calcul. Le test de séparation des cotisations et des données d’entreprise passe. |
| Objet de financement | Consommation mobilise le salaire sur les profils concernés. Fonds de roulement, trésorerie et stock mobilisent le délai client et, selon l’activité, le rapprochement des ventes ou stocks. Équipement et immobilier demandent une prévision couvrant l’échéance. Autre exige un avis motivé. Les services informels sans marchandises et les ventes datées ont des tests spécifiques. |

**Décision attendue du métier.** Dans les trois écarts, la prévision de 200 000 d’entrées et 50 000 de sorties donne 150 000. Le moteur applique le traitement de création après celui de campagne et réécrit la capacité. Les attentes des tests donnent selon le cas la priorité au revenu d’activité, au surplus de campagne ou à l’absence d’historique. Le code et ces attentes divergent dans les deux sens. La direction crédit devrait approuver, sur ces trois exemples chiffrés, la base retenue pour la capacité, le ratio de couverture du service de la dette et le blocage à la soumission. [Moteur financier](../backend/apps/credits/analytics.py) · [Parcours financiers](../backend/tests/test_analysis_path_pipelines.py) · [Restitution financière](../backend/tests/test_financial_readout.py)

## Droits et responsabilités

Deux choix de conception méritent un visa de la direction crédit. D’abord, les cinq dossiers initiaux ont atteint la mise en place avec le champ « objet du financement » vide dans la configuration locale de test. Or ce champ déclenche plusieurs épreuves de l’analyse. Si l’objet doit être connu avant accord dans une filiale, son absence doit faire partie des cas de refus en recette. Ensuite, l’historique du dépôt montre que la priorité donnée au prévisionnel en création a été introduite volontairement dans la révision `546ae67`. Cela rend plausible l’obsolescence de certaines assertions. L’arbitrage métier doit précéder une modification de la formule ou des attentes.

| Acteur | Preuve et limite |
|---|---|
| Chargé d’affaires | Un utilisateur sans privilèges administrateur crée le client, valide le KYC du jeu minimal, instruit puis soumet son dossier. Ce cumul est possible dans la configuration testée. |
| Analyste et contributeurs | Les droits distinguent consultation du dossier, ajout de contribution et modification de sa propre analyse. Les tests de packs et d’accès à l’analyse passent. Un écran simulé refuse toutefois l’ajout au contributeur du scénario. |
| Chef d’agence et comité | Le décideur du test est distinct du chargé d’affaires. Le quorum, le mandat délégué et le procès-verbal disposent de tests séparés. Le circuit du test complémentaire comporte une étape décisionnelle d’agence. |
| Administration crédit et opérations | La revue est rattachée au dossier, l’autorisation est nominative, le rôle d’exécution est contrôlé. Une modification des éléments de décision peut invalider la revue. |
| Lecture, agence et filiale | Les 17 tests des packs et les contrôles dédiés de périmètre passent. Dans la recette avec Django, le lecteur consulte la GED et le contrôle sur la vérification documentaire passe. Ces résultats décrivent les rôles livrés et les profils de recette. |

## Anomalies à traiter en priorité

| Priorité proposée | Entrée | Résultat constaté et effet | Critère de contre-recette |
|---|---|---|---|
| Bloquant · situation d’un prêt | Une ligne Vision, référence P1, encours 350 000, impayé et retard nuls | La sélection lève `UnboundLocalError` sur `row`. Le calcul direct avec deux prêts et une référence explicite réussit. L’ancien test de cumul de deux prêts sans référence échoue aussi, conformément au refus d’agréger. | Vérifier par le point d’entrée de consultation le prêt unique, deux prêts avec sélection et les références ambiguës. |
| Bloquant · échéance impayée | 7 500 échus depuis 10 jours, statut « Impayée » | Le résultat indique soldé, zéro impayé et zéro jour. Le contrôle du statut reconnaît « paye » à l’intérieur de « impayee ». | Vérifier séparément les libellés payés, impayés et partiellement payés du CBS de la filiale. |
| Bloquant · réponse vide | Situation avec une liste vide et aucun solde explicite | Le calcul déclare le prêt soldé. Une réponse incomplète peut donc alimenter un contrôle de solde avec une information fausse. | Une réponse vide doit donner « indéterminé » et empêcher une décision dépendant du solde. |
| Bloquant · prêt à jour | Encours 350 000, zéro impayé, zéro jour, CBS indiquant que le prêt est ouvert | Le normaliseur de recouvrement renvoie « soldé ». La lecture du service appelant montre qu’il peut alors fermer un prêt actif. | Le dossier de recouvrement peut être régularisé pendant que le prêt reste actif jusqu’à confirmation du solde. |
| Majeur · capacité | Trois scénarios de création/campagne ci-dessus | L’écart peut modifier la recevabilité d’un dossier. | Faire converger les valeurs enregistrées, affichées et utilisées pour la décision avec les exemples validés par le métier. |
| Majeur · poste de l’analyste | Tâche consultative présente dans sa file après soumission | Le scénario navigateur avec Django échoue sur le bouton « Décision à rendre ». Aucune décision de cet analyste n’est transmise dans ce scénario. La cause précise reste à isoler entre affichage, données de tâche et attente du test. | Depuis sa file, l’analyste transmet son avis puis le chef rend la décision dans le même scénario navigateur. |

Les huit échecs de l’interface simulée concernent le lien d’ajout d’analyse, le formulaire d’analyse, le choix de produit en mode local, la création et l’édition d’un dossier, l’objet en mode CBS, la saisie d’agence et le catalogue produit. Trois captures de formulaires montrent une erreur de lecture de `length` sur une valeur absente. Dans le test d’analyse, l’écran affiche un refus d’autorisation. Dans la campagne avec Django, la création du brouillon, l’enregistrement de l’analyse et la soumission fonctionnent. Il faut rapprocher les données simulées et les droits du contrat API avant de qualifier chaque échec comme défaut en exploitation.

Le scénario navigateur avec Django a été rejoué seul sur une base neuve. Il s’arrête plus tôt lors de ce second essai. La soumission répond avec le statut attendu, puis le test lit une liste de circuits vide alors qu’il en attend un. Le premier essai avait bien retrouvé le circuit et la tâche consultative. Ces deux observations établissent une recette navigateur instable. Elles ne permettent pas d’attribuer le blocage à une permission manquante. La contre-recette doit identifier la réponse de lecture postérieure à la soumission et vérifier la tâche affichée pour l’utilisateur connecté.

## Reproduire

Depuis `backend/`, avec l’environnement Python du projet, lancer `python -m pytest tests/test_credit_audit_journeys.py` pour les 35 combinaisons, les cinq contrôles de situation et les deux décisions négatives. Les assertions de situation servent désormais de tests de régression. La suite backend préexistante de 814 tests a été mesurée avant l’ajout de ce fichier. Depuis `frontend/`, lancer `npm run test:e2e` pour les réponses simulées et `npm run test:e2e:api:isolated` pour la recette sur Django local.

## Périmètre de la décision

La campagne vérifie des règles logicielles et des exemples de calcul. La calibration des seuils sur les impayés réels, le pouvoir de délégation validé par chaque filiale et le rapprochement comptable distant demandent des données et des validations métier distinctes. Pour lever les réserves de production, les priorités sont le solde et les impayés, l’arbitrage de capacité, puis le parcours de décision au poste de l’analyste.
