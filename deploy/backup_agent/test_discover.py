"""Les montages réseau non sélectionnés ne doivent pas bloquer le minuteur."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import discover


def mount(target, source, fstype, flags="rw"):
    return {"target": target, "source": source, "fstype": fstype, "options": flags,
            "id": 42, "uuid": None}


class DestinationInventoryTests(unittest.TestCase):
    def test_network_inventory_is_read_only_and_pins_the_source(self):
        entries = [mount("/", "/dev/root", "ext4"),
                   mount("/mnt/archives", "//nas/credit", "cifs"),
                   mount("/srv/partage", "nas:/export", "nfs4"),
                   mount("/mnt/readonly", "//nas/readonly", "smb3", "ro"),
                   mount("/proc", "proc", "proc")]
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "exchange").mkdir()
            def inventory():
                with patch.object(discover.subprocess, "check_output", return_value=json.dumps({"filesystems": entries})), \
                        patch.object(discover, "local_space", return_value=1024) as space:
                    discover.discover(state)
                    space.assert_called_once_with(discover.DEFAULT, entries[0])
                return json.loads((state / "exchange/inventory.json").read_text())["destinations"]
            destinations = inventory()
            self.assertEqual([d["kind"] for d in destinations], ["local", "network", "network"])
            self.assertIsNone(destinations[1]["free_bytes"])
            self.assertNotIn("source", destinations[1])
            roots = json.loads((state / "roots.json").read_text())
            self.assertEqual(roots[1]["source"], "//nas/credit")
            self.assertEqual(roots[1]["path"], "/mnt/archives/finflow-sauvegardes")
            entries[1]["source"] = "//autre-nas/credit"
            self.assertNotEqual(inventory()[1]["id"], destinations[1]["id"])


if __name__ == "__main__":
    unittest.main()
