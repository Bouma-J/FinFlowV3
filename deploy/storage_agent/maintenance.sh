#!/usr/bin/env bash
# Le déplacement, la mise à jour et les sauvegardes manipulent le même MinIO.
finflow_lock_storage() {
  local state="$1/.finflow-storage" lock="$1/.finflow-storage/operation.lock"
  [[ -d "$state" ]] || return 0
  # L'update et le restore appellent la sauvegarde dans un sous-processus.
  if [[ ! /proc/$$/fd/8 -ef "$lock" ]]; then
    exec 8>>"$lock" || return 1
  fi
  flock -x -w 10 8 || { echo "Le stockage fait déjà l’objet d’une opération. Réessayez après sa fin." >&2; return 1; }
  [[ ! -e "$state/move.json" ]] || {
    echo "Déplacement de stockage en cours de reprise. Consultez les paramètres FinFlow." >&2
    return 1
  }
}
