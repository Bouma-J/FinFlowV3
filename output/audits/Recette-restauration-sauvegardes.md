# FinFlow — Recette des sauvegardes et restaurations

29 décembre 2026 · Environnement de recette isolé · PostgreSQL 16 et MinIO

**Les deux restaurations complètes ont réussi**, l’une depuis un disque local ext4 et l’autre depuis un partage réseau SMB 3.1.1. Dans les deux cas, la base restaurée contient 127 tables. Le dossier de crédit de recette, son justificatif d’analyse et ses deux documents contractuels ont été retrouvés.

## Données et méthode

Le dossier fictif `CR-2026-00001` appartient au client `CLI-PRA`. Le montant demandé est de **20 000,00**. Avant la sauvegarde, le justificatif d’analyse `bilan.pdf` et le contrat généré `acte.pdf` étaient dans le premier bucket MinIO. Le contrat signé `signe.pdf` était dans le second bucket documentaire.

Pour chaque destination, la recette a exercé l’API avec un compte administrateur Groupe, testé l’écriture et la relecture, enregistré la destination et déclenché une sauvegarde complète. Chaque archive chiffrée a ensuite été relue depuis son emplacement et restaurée dans de nouveaux services PostgreSQL et MinIO. Les références du dossier et du client ainsi que le montant ont été relus en SQL. Les objets restaurés ont été comparés aux pièces d’origine par nom, taille et empreinte. Le contrôle a aussi suivi les références de la GED et des contrats dans la base restaurée.

## Résultats par destination

| Destination de l’archive | Base et dossier restaurés | Pièces relues et liens vérifiés | Configuration de l’instance |
|---|---|---|---|
| Dossier local sur ext4 | 127 tables. Références du dossier et du client, montant conformes. | 1 justificatif GED, 1 contrat généré et 1 contrat signé conformes sur les deux buckets. | Secrets déchiffrables et réglages de sauvegarde relus. |
| Partage Samba monté en SMB 3.1.1 | 127 tables. Mêmes références et même montant. | Les 3 pièces sont conformes, y compris le contrat signé du second bucket. | Secrets déchiffrables et réglages de sauvegarde relus. |

Pour ces deux essais, les réglages relus dans l’archive étaient une sauvegarde hebdomadaire, le fuseau `Africa/Dakar`, une conservation de 30 jours et le sous-dossier `Groupe/FinFlow`.

## Calendrier, défaillance et droits

| Situation exercée | Résultat observé |
|---|---|
| Échéance quotidienne sur le partage réseau | Le service a produit une archive à l’échéance prévue et affiché l’échéance du lendemain. Le fichier chiffré était présent côté serveur Samba. |
| Partage enregistré absent des montages disponibles | Le service a enregistré un échec. Le nombre d’archives sur le disque local est resté identique. |
| Contrôle des droits dans l’interface et l’API | L’administrateur Groupe a pu consulter les réglages, tester la destination, enregistrer et lancer la sauvegarde. Les essais de l’API ont confirmé le refus pour un administrateur de filiale, un superutilisateur hors périmètre Groupe et un utilisateur Groupe sans droits administratifs. |

## Vérification sur la préproduction

La recette porte sur des données fictives et un partage Samba de test. Le montage, les autorisations du NAS de la filiale, l’espace disponible et la durée de la capture sur le volume réel restent à vérifier sur la préproduction. La capture suspend temporairement les accès applicatifs pour conserver la cohérence entre la base et les pièces jointes.

Après la mise à jour, ouvrir **Administration → Supervision → Sauvegardes** avec un compte administrateur Groupe. Choisir le montage et le dossier de préproduction, utiliser **Tester la destination**, puis enregistrer le calendrier. Le calendrier historique de 02 h 30 continue jusqu’au premier enregistrement du nouveau réglage.

Pour contrôler une archive obtenue sur cette instance, l’exploitant peut lancer les commandes suivantes sur une machine de recette disposant des outils FinFlow, de Docker et de la phrase de sauvegarde appropriée. Remplacer le chemin d’exemple par celui du fichier à vérifier. La cible `drill` crée un environnement de restauration temporaire.

```bash
archive='/chemin/vers/archive.tar.gz.gpg'
sudo /opt/finflow/scripts/verify.sh "$archive"
sudo /opt/finflow/scripts/restore.sh --target drill --snapshot "$archive"
```

Les modalités de montage du partage et de conservation des archives figurent dans le [guide de déploiement Ubuntu](../../documentation/13-guide-deploiement-ubuntu.md#11-sauvegardes).
