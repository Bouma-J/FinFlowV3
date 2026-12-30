"""Exécuté par manage.py shell après restauration, avec les réglages de l'instance."""
import hashlib
import json
import os
import sys

from django.core.files.storage import default_storage

from apps.common.attachment_storage import destination_storage


for destination, sample in json.load(sys.stdin).items():
    expected = os.environ[f"FINFLOW_EXPECTED_{destination.upper()}"]
    if not expected:
        continue
    if destination_storage(destination).bucket_name != expected:
        raise ValueError(f"Le bucket actif de FinFlow diffère du bucket restauré ({destination}).")
    if sample:
        digest = hashlib.sha256()
        with default_storage.open(sample["file"], "rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != sample["sha256"]:
            raise ValueError(f"Le contenu relu par FinFlow diffère du contenu restauré ({destination}).")
        print(f"Lecture par FinFlow et empreinte confirmées ({destination}).")
