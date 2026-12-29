"""Compatibilité des installations antérieures et des opérations de reprise (Linux)."""
import os
from pathlib import Path
import stat
import tempfile
import unittest

import passfile


@unittest.skipUnless(os.geteuid() == 0, "La configuration d'exploitation Ubuntu appartient à root.")
class PassfileTests(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.root = Path(base.name)
        self.instance = self.root / "finflow"
        self.state = self.instance / ".finflow-backup"
        self.state.mkdir(parents=True)
        self.cron = self.root / "finflow-backup"
        self.secret = self.root / "secret"
        self.secret.write_bytes(b"original")
        self.secret.chmod(0o600)

    def resolve(self, explicit=None, ensure=False):
        return passfile.passfile(self.instance, explicit, ensure, self.cron)

    def write_legacy_cron(self, instance):
        self.cron.write_text(
            f"30 2 * * * root FINFLOW_DIR={instance} BACKUP_ROOT=/var/backups/finflow "
            f"BACKUP_PASSPHRASE_FILE={self.secret} {instance}/deploy/backup/backup.sh "
            ">> /var/log/finflow-backup.log 2>&1\n"
        )

    def set_agent(self, path):
        agent = self.state / "agent.env"
        agent.write_text(f'BACKUP_PASSPHRASE_FILE="{path}"\n')
        agent.chmod(0o600)

    def test_legacy_selected_before_agent_install_without_regeneration(self):
        self.write_legacy_cron(self.instance)
        self.assertEqual(self.resolve(ensure=True), self.secret)
        self.assertEqual(self.secret.read_bytes(), b"original")
        self.secret.unlink()
        with self.assertRaisesRegex(ValueError, "coffre"):
            self.resolve(ensure=True)
        self.assertFalse(self.secret.exists())

    def test_unrelated_instance_or_unrecognized_command_ignored(self):
        self.write_legacy_cron(self.root / "other")
        self.assertEqual(self.resolve(), passfile.DEFAULT)
        self.write_legacy_cron(self.instance)
        marker = self.root / "executed"
        self.cron.write_text(self.cron.read_text().rstrip() + f" && touch {marker}\n")
        self.assertEqual(self.resolve(), passfile.DEFAULT)
        self.assertFalse(marker.exists())

    def test_legacy_unquoted_paths_with_spaces_and_trailing_slash(self):
        self.instance = self.root / "FinFlow recette"
        self.secret = self.root / "phrase de recette"
        self.write_legacy_cron(str(self.instance) + "/")
        self.assertEqual(self.resolve(), self.secret)

    def test_explicit_then_private_agent_take_precedence_over_cron(self):
        self.write_legacy_cron(self.instance)
        other = self.root / "restored pass"
        self.set_agent(other)
        self.assertEqual(self.resolve(), other)
        self.assertEqual(self.resolve(str(self.secret)), self.secret)

    def test_fresh_secret_parent_permissions_and_contents_unchanged_on_update(self):
        parent = self.root / "etc"
        parent.mkdir(mode=0o755)
        parent.chmod(0o755)
        target = parent / "pass"
        self.assertEqual(self.resolve(str(target), ensure=True), target)
        phrase = target.read_bytes()
        self.assertGreater(len(phrase), 32)
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.set_agent(target)
        self.assertEqual(self.resolve(ensure=True), target)
        self.assertEqual(target.read_bytes(), phrase)

    def test_guarded_cron_quotes_paths_with_shell_and_cron_characters(self):
        target = self.root / "pass d'archives $(echo 50%)"
        self.cron.write_text(passfile.cron_line(self.instance, target) + "\n")
        self.assertEqual(self.resolve(), target)

    def test_reject_symlink_or_public_agent_environment(self):
        agent = self.state / "agent.env"
        agent.symlink_to(self.secret)
        with self.assertRaises(OSError):
            self.resolve()
        agent.unlink()
        self.set_agent(self.secret)
        agent.chmod(0o644)
        with self.assertRaises(ValueError):
            self.resolve()


if __name__ == "__main__":
    unittest.main()
