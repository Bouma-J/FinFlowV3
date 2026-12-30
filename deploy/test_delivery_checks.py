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
def served(page, health, health_redirect=None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/v1/health/" and health_redirect:
                self.send_response(301)
                self.send_header("Location", health_redirect)
                self.end_headers()
                return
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
    with served(frontend, b'{"ready":true}', health_redirect="/autre-sante/") as url:
        with pytest.raises(ValueError, match="redirections"):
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


def test_restore_uses_source_bucket_even_with_identical_keys(tmp_path):
    files = {}
    for folder, content in (("minio", b"serveur"), ("nas", b"nas")):
        bucket = tmp_path / folder
        bucket.mkdir()
        (bucket / "piece.pdf").write_bytes(content)
        files[folder] = {"inventory": objects.inventory(bucket)}
    (tmp_path / "manifest.json").write_text(json.dumps({"files": files}))
    links = tmp_path / "references.json"
    links.write_text(json.dumps([
        {"kind": "GED", "file": "~nas/piece.pdf", "dossier": "CR-01",
         "sha256": files["nas"]["inventory"]["piece.pdf"][1]},
        {"kind": "contrat", "file": "piece.pdf", "dossier": "CR-02",
         "sha256": files["minio"]["inventory"]["piece.pdf"][1]},
    ]))
    objects.verify(tmp_path, tmp_path / "minio", links, tmp_path / "nas")
    with pytest.raises(ValueError, match="relecture NAS"):
        objects.verify(tmp_path, tmp_path / "minio", links)
    with pytest.raises(ValueError, match="objets NAS"):
        objects.verify(tmp_path, tmp_path / "minio", links, tmp_path / "minio")
    links.write_text(json.dumps([{
        "kind": "GED", "file": "~nas/piece.pdf", "dossier": "CR-01",
        "sha256": files["minio"]["inventory"]["piece.pdf"][1],
    }]))
    with pytest.raises(ValueError, match="absente ou altérée"):
        objects.verify(tmp_path, tmp_path / "minio", links, tmp_path / "nas")


def test_server_only_snapshot_detects_historical_files_and_active_nas():
    settings = b"COPY public.configuration_attachmentstoragesettings (id, destination) FROM stdin;\n"
    approved = b"COPY public.credits_approval (id, snapshot) FROM stdin;\n"
    objects.check_server_only_dump([settings, b"1\tserver\n", b"\\.\n", approved,
                                    b'4\t{"file":"credits/filiale/piece.pdf"}\n'])
    with pytest.raises(ValueError, match="configuration NAS"):
        objects.check_server_only_dump([settings, b"1\tnas\n"])
    with pytest.raises(ValueError, match="configuration NAS"):
        objects.check_server_only_dump([approved, b'4\t{"file":"~nas/credits/filiale/piece.pdf"}\n'])
