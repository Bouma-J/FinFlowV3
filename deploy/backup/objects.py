"""Inventaire du contenu GED et contrôle de lecture après restauration."""
import argparse
import hashlib
import json
from pathlib import Path


def inventory(root):
    entries = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Lien symbolique inattendu dans la copie du bucket.")
        if path.is_file():
            digest = hashlib.sha256()
            size = 0
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    size += len(block)
                    digest.update(block)
            entries[path.relative_to(root).as_posix()] = [size, digest.hexdigest()]
    return entries


def verify(snapshot, restored=None, references=None):
    manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
    bucket = manifest["files"].get("minio") or {}
    expected = bucket.get("inventory")
    source = snapshot / "minio"
    if bucket.get("included") is False:
        print("Sauvegarde partielle : le stockage documentaire a été exclu.")
        return
    if expected is not None and not source.is_dir():
        raise ValueError("Répertoire du bucket absent du snapshot.")
    if restored is not None and not restored.is_dir():
        raise ValueError("Copie de relecture du bucket restauré absente.")
    if expected is None:
        print("Ancienne sauvegarde sans empreintes GED individuelles.")
        if restored is None:
            return
        expected = inventory(source)
    actual = inventory(restored if restored is not None else source)
    if actual != expected:
        raise ValueError("Le contenu, le nom ou le nombre des objets GED a changé.")
    if references:
        counts = {}
        for row in json.loads(references.read_text(encoding="utf-8")):
            key = row["file"]
            if key not in actual or (row.get("sha256") and actual[key][1] != row["sha256"]):
                raise ValueError(f"Pièce liée au dossier absente ou altérée ({row['kind']}, dossier {row['dossier']}).")
            counts[row["kind"]] = counts.get(row["kind"], 0) + 1
        print("Fichiers de dossiers relus dans le stockage restauré :", counts)
    print(f"{len(actual)} objets contrôlés par nom, taille et empreinte.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["record", "verify"])
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--restored", type=Path)
    parser.add_argument("--references", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "record":
            path = args.snapshot / "manifest.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["files"]["minio"]["inventory"] = inventory(args.snapshot / "minio")
            path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        else:
            verify(args.snapshot, args.restored, args.references)
    except (OSError, KeyError, ValueError) as exc:
        parser.exit(1, f"Contrôle GED en échec : {exc}\n")
