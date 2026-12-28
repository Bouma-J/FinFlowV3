"""Recette isolée du contrôle d'entrée et du contrôle GED de restauration."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
from pathlib import Path
from threading import Thread

import pytest


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ROOT = Path(__file__).resolve().parent
entry = load(ROOT / "check-public-entry.py")
objects = load(ROOT / "backup" / "objects.py")


@contextmanager
def served(page, health):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = page if self.path == "/" else health
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def test_public_entry_requires_both_finflow_and_ready():
    frontend = (ROOT.parent / "frontend" / "index.html").read_bytes()
    with served(frontend, b'{"ready":true}') as url:
        entry.check(url)
    with served(b"<title>Apache</title>", b'{"ready":true}') as url:
        with pytest.raises(ValueError, match="interface FinFlow"):
            entry.check(url)
    with served(frontend, b'{"ready":false}') as url:
        with pytest.raises(ValueError, match="disponibilit"):
            entry.check(url)


def test_restored_documents_and_contracts_are_read_and_compared(tmp_path):
    source = tmp_path / "minio"
    restore = tmp_path / "restored"
    for folder in (source, restore):
        folder.mkdir()
        (folder / "identite.pdf").write_bytes(b"piece")
        (folder / "contrat.pdf").write_bytes(b"signe")
    inventory = objects.inventory(source)
    (tmp_path / "manifest.json").write_text(json.dumps({"files":{"minio":{"inventory":inventory}}}))
    links = tmp_path / "references.json"
    links.write_text(json.dumps([
        {"kind":"GED", "file":"identite.pdf", "dossier":"DOS1", "sha256":inventory["identite.pdf"][1]},
        {"kind":"contrat", "file":"contrat.pdf", "dossier":"DOS1"},
    ]))
    objects.verify(tmp_path, restore, links)
    (restore / "contrat.pdf").write_bytes(b"autre")
    with pytest.raises(ValueError, match="contenu"):
        objects.verify(tmp_path, restore, links)
    (restore / "contrat.pdf").write_bytes(b"signe")
    links.write_text(json.dumps([{"kind":"GED", "file":"incorrect.pdf", "dossier":"DOS1"}]))
    with pytest.raises(ValueError, match="dossier absente"):
        objects.verify(tmp_path, restore, links)
