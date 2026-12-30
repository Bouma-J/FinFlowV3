"""Inventaire du contenu GED et contrôle de lecture après restauration."""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path


def check_server_only_dump(lines):
    """Contrôle aussi les chemins historiques présents dans les instantanés JSON."""
    in_copy = False
    destination_column = None
    nas_reference = re.compile(rb'(?:^|\t|")~nas/')
    for line in lines:
        if not in_copy:
            if line.startswith(b"COPY ") and line.rstrip().endswith(b"FROM stdin;"):
                in_copy = True
                destination_column = None
                if b".configuration_attachmentstoragesettings (" in line:
                    columns = line.split(b"(", 1)[1].split(b")", 1)[0].split(b", ")
                    destination_column = columns.index(b"destination")
            continue
        if line.rstrip(b"\r\n") == b"\\.":
            in_copy = False
            continue
        if nas_reference.search(line) or (
            destination_column is not None
            and line.rstrip(b"\r\n").split(b"\t")[destination_column] == b"nas"
        ):
            raise ValueError("La base référence le NAS. Rétablir la configuration NAS pour une sauvegarde complète.")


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


def reference_rows(path):
    with path.open(encoding="utf-8") as stream:
        first = stream.readline()
        if first.lstrip().startswith("["):
            # Accepter aussi les listes JSON produites par les anciens outils.
            yield from json.loads(first + stream.read())
        elif first:
            yield json.loads(first)
            for line in stream:
                yield json.loads(line)


def check_references(references, server, nas, samples_out=None):
    counts = {}
    samples = {"server": None, "nas": None}
    for row in reference_rows(references):
        name = row["file"].replace("\\", "/")
        on_nas = name.startswith("~nas/")
        key = name.removeprefix("~nas/")
        store = nas if on_nas else server
        if key not in store or (row.get("sha256") and store[key][1] != row["sha256"]):
            raise ValueError(f"Pièce liée au dossier absente ou altérée ({row['kind']}, référence {row['dossier']}).")
        counts[row["kind"]] = counts.get(row["kind"], 0) + 1
        destination = "nas" if on_nas else "server"
        size, digest = store[key]
        sample = samples[destination]
        if sample is None or size < sample["size"]:
            samples[destination] = {"file": name, "size": size, "sha256": digest}
    if samples_out:
        samples_out.write_text(json.dumps(samples), encoding="utf-8")
    print("Références documentaires contrôlées :", counts)


def verify(snapshot, restored=None, references=None, restored_nas=None, samples_out=None):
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
    nas_manifest = manifest["files"].get("nas")
    nas_source = snapshot / "nas"
    nas = {}
    if nas_manifest is not None:
        if not nas_source.is_dir():
            raise ValueError("Répertoire du bucket NAS absent du snapshot.")
        nas_copy = restored_nas if restored is not None else nas_source
        if nas_copy is None or not nas_copy.is_dir():
            raise ValueError("Copie de relecture NAS absente.")
        nas = inventory(nas_copy)
        if nas != nas_manifest.get("inventory"):
            raise ValueError("Le contenu ou le nombre des objets NAS a changé.")
    elif nas_source.exists() or restored_nas is not None:
        raise ValueError("Le bucket NAS est absent du manifeste.")
    if references:
        check_references(references, actual, nas, samples_out)
    print(f"{len(actual)} objets serveur et {len(nas)} objets NAS contrôlés par nom, taille et empreinte.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["record", "verify", "check-server-only"])
    parser.add_argument("snapshot", type=Path, nargs="?")
    parser.add_argument("--restored", type=Path)
    parser.add_argument("--restored-nas", type=Path)
    parser.add_argument("--references", type=Path)
    parser.add_argument("--samples-out", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "check-server-only":
            check_server_only_dump(sys.stdin.buffer)
        elif args.snapshot is None:
            parser.error("Le dossier du snapshot est requis.")
        elif args.action == "record":
            path = args.snapshot / "manifest.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["files"]["minio"]["inventory"] = inventory(args.snapshot / "minio")
            if "nas" in manifest["files"]:
                manifest["files"]["nas"]["inventory"] = inventory(args.snapshot / "nas")
            if args.references:
                check_references(args.references, manifest["files"]["minio"]["inventory"],
                                 manifest["files"].get("nas", {}).get("inventory", {}))
            path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        else:
            verify(args.snapshot, args.restored, args.references, args.restored_nas, args.samples_out)
    except (OSError, KeyError, ValueError) as exc:
        parser.exit(1, f"Contrôle GED en échec : {exc}\n")
