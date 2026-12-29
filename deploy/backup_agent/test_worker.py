"""Recette Linux du traitement des demandes, du calendrier et de la conservation."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import worker


UTC = timezone.utc
CONFIG = {"destination_id": "disk-a", "folder": "Groupe/Crédits", "enabled": True,
          "frequency": "daily", "time": "02:30", "weekday": None, "timezone": "Europe/Paris",
          "retention_days": 30}


class ScheduleTests(unittest.TestCase):
    def test_daily_dst(self):
        # Heure sautée au printemps et deux occurrences à l'automne.
        self.assertEqual(worker.next_run(CONFIG, datetime(2026, 3, 29, 0, tzinfo=UTC)),
                         "2026-03-29T01:30:00+00:00")
        self.assertEqual(worker.next_run(CONFIG, datetime(2026, 10, 25, 0, tzinfo=UTC)),
                         "2026-10-25T00:30:00+00:00")
        self.assertEqual(worker.next_run(CONFIG, datetime(2026, 10, 25, 1, tzinfo=UTC)),
                         "2026-10-26T01:30:00+00:00")

    def test_weekly_and_suspended(self):
        schedule = dict(CONFIG, frequency="weekly", weekday=0, timezone="Africa/Dakar")
        after = datetime(2026, 7, 20, 12, tzinfo=UTC)
        self.assertEqual(worker.next_run(schedule, after), "2026-07-27T02:30:00+00:00")
        self.assertIsNone(worker.next_run(dict(schedule, enabled=False), after))

    def test_invalid_schedule(self):
        for changes in ({"weekday": True}, {"frequency": "weekly"}, {"retention_days": False},
                        {"retention_days": 0}, {"enabled": "yes"}, {"timezone": "../etc"},
                        {"time": "25:63"}, {"extra": "x"}):
            with self.subTest(changes=changes), self.assertRaises(worker.BackupError):
                worker.validate_config(dict(CONFIG, **changes))


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.state = base / "state"
        self.instance = base / "finflow"
        self.staging = base / "staging"
        self.disk = base / "disk"
        self.spool = self.state / "exchange"
        for path in (self.instance, self.disk, self.spool / "results", self.spool / "requests"):
            path.mkdir(parents=True)
        mount = worker.mount_record(self.disk)
        self.record = {"id": "disk-a", "path": str(self.disk), "source": mount["source"],
                       "fstype": mount["fstype"], "mount": mount["target"], "kind": "local"}
        self.write_roots([self.record])
        self.reload()
        self.folder = self.disk / CONFIG["folder"]

    def reload(self):
        self.agent = worker.Worker(self.instance, self.state, self.spool, self.staging)

    def write_roots(self, roots):
        (self.state / "roots.json").write_text(json.dumps(roots))

    def request(self, action, job_id=None, **fields):
        job = job_id or str(uuid4())
        path = self.spool / "requests" / f"{job}.json"
        path.write_text(json.dumps(dict(id=job, action=action, **fields)))
        self.agent.tick()
        self.assertFalse(path.exists())
        return json.loads((self.spool / "results" / path.name).read_text())

    @staticmethod
    def archive(_instance, work, _config):
        artifact = work / "snapshot.tar.gz.gpg"
        artifact.write_bytes(os.urandom(32768))
        return artifact

    def test_initial_state_and_probe(self):
        self.agent.tick()
        state = json.loads((self.spool / "state.json").read_text())
        self.assertIsNone(state["config"])
        self.assertEqual(state["history"], [])
        self.assertEqual(self.request("test", destination_id="disk-a", folder="")["status"], "succeeded")
        self.assertEqual(list(self.disk.iterdir()), [])
        self.assertIsNone(self.agent.db["config"])

    def test_probe_refuses_paths_links_and_inactive_share(self):
        for name in ("../x", "/etc", "a//b", "a./etc", "x"*65, "A\u0301"):
            with self.subTest(name=name):
                self.assertEqual(self.request("test", destination_id="disk-a", folder=name)["status"], "failed")
        (self.disk / "link").symlink_to(self.instance, target_is_directory=True)
        self.assertEqual(self.request("test", destination_id="disk-a", folder="link/x")["status"], "failed")
        self.assertFalse((self.instance / "x").exists())
        self.write_roots([dict(self.record, source="//nas/finflow", kind="network")])
        self.assertEqual(self.request("test", destination_id="disk-a", folder="new")["status"], "failed")
        self.assertFalse((self.disk / "new").exists())

    def test_rejected_configuration_preserves_schedule_offline_disable_is_possible(self):
        self.assertEqual(self.request("configure", config=CONFIG)["status"], "succeeded")
        self.assertTrue((self.state / "configured").exists())
        due = self.agent.db["next_run_at"]
        self.write_roots([])
        self.reload()
        self.assertEqual(self.request("configure", config=dict(CONFIG, folder="new"))["status"], "failed")
        self.assertEqual(self.agent.db["next_run_at"], due)
        self.assertEqual(self.request("configure", config=dict(CONFIG, enabled=False))["status"], "succeeded")
        self.assertIsNone(self.agent.db["next_run_at"])

    def test_complete_manual_command_retry_once(self):
        self.request("configure", config=dict(CONFIG, enabled=False))
        with patch.object(worker, "build_archive", side_effect=self.archive) as build:
            result = self.request("run")
            self.assertEqual(result["status"], "succeeded")
            self.reload()
            self.assertEqual(self.request("run", result["id"]), result)
            build.assert_called_once()
        archive = self.folder / self.agent.db["history"][0]["archive"]
        self.assertTrue(archive.is_file())
        self.assertEqual(len(self.agent.db["archives"]), 1)
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_retention_only_owned_verified_archives_after_success(self):
        self.request("configure", config=CONFIG)
        with patch.object(worker, "build_archive", side_effect=self.archive):
            first = self.request("run")
            second = self.request("run")
        self.assertEqual(first["status"], second["status"])
        preserved, stale = self.agent.db["archives"]
        for entry in (stale, preserved):
            entry["finished_at"] = (worker.now() - timedelta(days=31)).isoformat()
        expired = self.folder / stale["archive"]
        changed = self.folder / preserved["archive"]
        changed.write_bytes(b"autre")
        foreign = self.folder / f"finflow-20010101T000000Z-{uuid4()}.tar.gz.gpg"
        foreign.write_bytes(b"externe")
        with patch.object(worker, "build_archive", side_effect=worker.BackupError("Source indisponible.")):
            self.assertEqual(self.request("run")["status"], "failed")
        self.assertTrue(expired.exists())
        with patch.object(worker, "build_archive", side_effect=self.archive):
            result = self.request("run")
        self.assertEqual(result["status"], "succeeded")
        self.assertIn("Conservation", result["message"])
        self.assertFalse(expired.exists())
        self.assertEqual(changed.read_bytes(), b"autre")
        self.assertEqual(foreign.read_bytes(), b"externe")

    def test_once_catchup_after_restart(self):
        self.request("configure", config=CONFIG)
        self.agent.db["next_run_at"] = (worker.now() - timedelta(days=7)).isoformat()
        self.agent.save()
        self.reload()
        with patch.object(worker, "build_archive", side_effect=self.archive) as build:
            self.agent.tick()
            self.reload()
            self.agent.tick()
            build.assert_called_once()
        self.assertEqual(self.agent.db["history"][0]["trigger"], "scheduled")
        self.assertEqual(self.agent.db["history"][0]["status"], "succeeded")
        self.assertGreater(datetime.fromisoformat(self.agent.db["next_run_at"]), worker.now())

    def test_readback_failure_leaves_no_archive(self):
        self.request("configure", config=CONFIG)
        digest = worker.digest_file
        def corrupt(fd, name):
            return "invalid" if name.endswith(".partial") else digest(fd, name)
        with patch.object(worker, "build_archive", side_effect=self.archive), patch.object(worker, "digest_file", corrupt):
            self.assertEqual(self.request("run")["status"], "failed")
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertIsNone(self.agent.db["last_success_at"])
        self.assertEqual(self.agent.db["archives"], [])

    def test_share_disappears_before_run_without_fallback_or_capture(self):
        self.request("configure", config=CONFIG)
        self.write_roots([dict(self.record, source="//other-server/data")])
        with patch.object(worker, "build_archive") as build:
            self.assertEqual(self.request("run")["status"], "failed")
            build.assert_not_called()
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_private_staging_cannot_be_created_on_a_network_or_unknown_filesystem(self):
        for fstype in ("cifs", "nfs4", "fuse.sshfs", "9p"):
            with self.subTest(fstype=fstype), patch.object(worker, "mount_record", return_value={"fstype": fstype}):
                with self.assertRaisesRegex(worker.BackupError, "disque local"):
                    with self.agent.workspace(str(uuid4())):
                        self.fail("La zone de travail réseau a été ouverte.")
                self.assertFalse(self.staging.exists())

    def test_interrupted_after_publish_is_recovered_once(self):
        self.request("configure", config=CONFIG)
        jid = str(uuid4())
        with patch.object(worker, "build_archive", side_effect=self.archive), \
                patch.object(self.agent, "finish", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.request("run", jid)
        self.reload()
        with patch.object(worker, "build_archive") as build:
            self.agent.tick()
            build.assert_not_called()
        self.assertEqual(self.agent.db["history"][0]["status"], "succeeded")
        self.assertEqual(self.agent.db["archives"][0]["id"], jid)
        self.assertEqual(json.loads((self.spool / "results" / f"{jid}.json").read_text())["status"], "succeeded")

    def test_noreplace_on_existing_archive(self):
        self.request("configure", config=CONFIG)
        with self.agent.open_destination(CONFIG) as fd:
            (self.folder / "src").write_bytes(b"new")
            (self.folder / "dst").write_bytes(b"original")
            with self.assertRaises((worker.BackupError, FileExistsError)):
                worker.rename_new(fd, "src", "dst")
        self.assertEqual((self.folder / "dst").read_bytes(), b"original")

    def test_build_archive_hardens_scope_and_checks_result(self):
        self.staging.mkdir(mode=0o700)
        (self.instance / ".env").write_text("FIELD_ENCRYPTION_KEY=test\n")
        commands = []
        def execute(args, **kwargs):
            env = kwargs["env"]
            commands.append(Path(args[1]).name)
            self.assertEqual(Path(env["BACKUP_ROOT"]).parent, self.staging)
            self.assertEqual(env["SKIP_APP_PAUSE"], "0")
            self.assertEqual(env["SKIP_MINIO"], "0")
            self.assertEqual(env["SKIP_SECRETS"], "0")
            self.assertFalse(env["BACKUP_OFFSITE_DIR"])
            self.assertEqual(json.loads(Path(env["FINFLOW_BACKUP_SETTINGS_FILE"]).read_text()), CONFIG)
            if commands == ["backup.sh"]:
                snaps = Path(env["BACKUP_ROOT"]) / "snapshots"
                snaps.mkdir(parents=True)
                (snaps / "stamp.tar.gz.gpg").write_bytes(b"sample")
            return type("Result", (), {"returncode": 0})
        with patch.object(worker.subprocess, "run", side_effect=execute), \
                patch.dict(os.environ, {"BACKUP_PASSPHRASE": "test", "SKIP_MINIO": "1"}):
            worker.build_archive(self.instance, self.staging, CONFIG)
        self.assertEqual(commands, ["backup.sh", "verify.sh"])


if __name__ == "__main__":
    unittest.main()
