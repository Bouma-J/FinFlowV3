"""Recette Linux du déplacement et de la reprise après interruption."""
import json
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

if sys.platform != "linux":
    raise unittest.SkipTest("Agent d'exploitation Ubuntu")

from worker import Minio, MoveError, Worker, checked_target, disk_identity, inspect_tree, publish


class PublicationMinioTests(unittest.TestCase):
    def test_health_uses_interface_published_by_each_deployment_mode(self):
        for binding, authority in [
            ("10.2.203.144:9000", "10.2.203.144:9000"),
            ("127.0.0.1:19000", "127.0.0.1:19000"),
            ("0.0.0.0:9000", "127.0.0.1:9000"),
            ("[::]:9000", "[::1]:9000"),
        ]:
            with self.subTest(binding=binding):
                self.assertEqual(Minio.readiness_url([binding]), f"http://{authority}/minio/health/ready")


class MinioFixture:
    def __init__(self, source):
        self.source = self.active = source
        self.online = True
        self.stops = 0

    def container(self):
        return "fixture"

    def running(self, container):
        return self.online

    def mount(self, container):
        return self.active

    def ready(self, container):
        if not self.online:
            raise MoveError("Service arrêté.")

    def stop(self, container):
        self.online = False
        self.stops += 1

    def start_original(self, container):
        self.online = True
        self.active = self.source

    def activate(self, target):
        self.online = True
        self.active = target


@unittest.skipUnless(os.getuid() == 0, "Les répertoires de l’agent appartiennent à root.")
class MoveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        state, spool = base / "state", base / "exchange"
        self.root, self.source = base / "disk", base / "source"
        for path in (state, spool / "requests", spool / "results", self.root,
                     self.source / ".minio.sys", self.source / "credits/FIL01/CR-2026-00001/analyse"):
            path.mkdir(parents=True)
        self.key = "credits/FIL01/CR-2026-00001/analyse/bilan.pdf"
        (self.source / self.key).write_bytes(b"document confidentiel")
        (self.source / ".minio.sys/format.json").write_bytes(b"format")
        self.record = {"id": "disk2", "path": str(self.root), "device": disk_identity(self.root), "label": "Disque 2"}
        publish(state / "roots.json", [self.record])
        self.worker = Worker(base, state, spool)
        self.minio = self.worker.minio = MinioFixture(self.source)
        self.job = str(uuid4())
        self.request = spool / "requests" / (self.job + ".json")
        self.result = spool / "results" / self.request.name
        self.payload = {"id": self.job, "disk_id": "disk2", "folder": "Pièces de crédit/Archives 2026"}
        self.target = self.root / self.payload["folder"]
        publish(self.request, self.payload)

    def status(self):
        return json.loads(self.result.read_text())["status"]

    def test_verified_copy_preserves_archive_and_replayed_request_is_ignored(self):
        self.worker.cycle()
        self.assertEqual(self.status(), "succeeded")
        self.assertEqual(self.minio.active, self.target)
        self.assertEqual(list(inspect_tree(self.source)), list(inspect_tree(self.target)))
        self.assertFalse(self.worker.journal.exists())
        publish(self.request, {**self.payload, "folder": "autre"})
        self.worker.cycle()
        self.assertEqual(self.minio.stops, 1)
        self.assertFalse((self.root / "autre").exists())

    def test_corrupted_destination_rolls_back_before_activation(self):
        def corrupt(directory, **kwargs):
            if directory == self.target:
                (directory / self.key).write_bytes(b"alteration")
            return inspect_tree(directory, **kwargs)
        with patch("worker.inspect_tree", side_effect=corrupt):
            self.worker.cycle()
        self.assertEqual(self.status(), "failed")
        self.assertEqual(self.minio.active, self.source)
        self.assertTrue(self.minio.online)

    def test_crash_during_copy_recovers_original_service(self):
        with patch("worker.copy_and_verify", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.worker.cycle()
        self.assertFalse(self.minio.online)
        self.worker.cycle()
        self.assertTrue(self.minio.online)
        self.assertEqual(self.status(), "failed")
        self.assertEqual(self.minio.active, self.source)

    def test_crash_after_activation_never_loses_a_new_upload(self):
        def activate_then_crash(target):
            self.minio.online, self.minio.active = True, target
            (target / "nouveau.pdf").write_bytes(b"apres validation")
            raise KeyboardInterrupt
        with patch.object(self.minio, "activate", side_effect=activate_then_crash), self.assertRaises(KeyboardInterrupt):
            self.worker.cycle()
        self.worker.cycle()
        self.assertEqual(self.status(), "succeeded")
        self.assertEqual(self.minio.active, self.target)
        self.assertEqual((self.target / "nouveau.pdf").read_bytes(), b"apres validation")

    def test_offline_disk_and_invalid_paths_never_stop_minio(self):
        (self.root / "lien").symlink_to(self.source, target_is_directory=True)
        (self.root / "plein").mkdir()
        (self.root / "plein/conserver").touch()
        for folder in ("../autre", "/etc", "lien/sous-dossier", "plein", "", "fin.", "début ",
                       "a//b", "x/$x", "x/.hidden", "é" * 33):
            with self.subTest(folder=folder), self.assertRaises(MoveError):
                checked_target(self.record, folder, self.source)
        with self.assertRaises(MoveError):
            checked_target({**self.record, "device": "absent"}, "dossier", self.source)
        self.assertFalse((self.source / "sous-dossier").exists())
        self.assertEqual(self.minio.stops, 0)

    def test_source_with_unexpected_link_is_refused(self):
        (self.source / "lien").symlink_to("/etc/passwd")
        self.worker.cycle()
        self.assertEqual(self.status(), "failed")
        self.assertEqual(self.minio.active, self.source)
        self.assertTrue(self.minio.online)

    def test_forward_recovery_refuses_writable_old_service(self):
        controller = Minio(self.source.parent)
        with (patch.object(controller, "compose", return_value="fixture") as compose,
              patch.object(controller, "running", return_value=True),
              patch.object(controller, "mount", return_value=self.source),
              self.assertRaises(MoveError)):
            controller.activate(self.target)
        compose.assert_called_once_with("ps", "-q", "--all", "minio")
        self.assertFalse((controller.instance / ".finflow-storage.override.json").exists())


if __name__ == "__main__":
    unittest.main()
