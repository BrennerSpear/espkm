"""Only disposable synthetic input. Never contact a board, a real Mac or a tailnet."""

import hashlib
import secrets
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from qemu_machine import ROOT, RP, certificate
from tools.provision import FACTORY_SIZE, make_factory


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        cert, key = certificate()
        self.args = {
            "cert": cert,
            "key": key,
            "host": RP,
            "hmac_key": secrets.token_bytes(32),
            "generation": 1,
            "bootstrap": secrets.token_urlsafe(32),
            "agent": secrets.token_urlsafe(32),
            "router": "192.168.8.1",
            "ssid": b"Synthetic Wi-Fi",
            "psk": secrets.token_hex(16).encode(),
        }

    def test_invalid_input_rejected_before_generation(self):
        for changes in (
            {"host": "https://espkm.test"},
            {"host": "127.0.0.1"},
            {"host": "elsewhere.test"},
            {"host": "ESPKM.test"},
            {"key": certificate()[1]},
            {"generation": 0},
            {"generation": -1},
            {"bootstrap": None},
            {"generation": 1 << 32},
            {"agent": self.args["bootstrap"]},
            {"bootstrap": "weak"},
            {"hmac_key": secrets.token_bytes(31)},
            {"router": "8.8.8.8"},
            {"router": "100.65.1.2"},
            {"router": "127.0.0.1"},
            {"router": None},
            {"ml_key": "tskey-auth-" + secrets.token_urlsafe(32)},
            {"router": None, "ml_key": "invalid"},
            {"ssid": b"", "psk": b""},
            {"ssid": b"a" * 33},
            {"psk": b"short"},
            {"psk": b"x" * 64},
            {"ssid": b"nul\x00here"},
        ):
            with self.subTest(fields=list(changes)), self.assertRaises(ValueError):
                make_factory(**(self.args | changes))

    def test_native_node_secret_is_encrypted(self):
        auth = "tskey-auth-" + secrets.token_urlsafe(32)
        image = make_factory(**(self.args | {"ml_key": auth, "router": None}))
        self.assertEqual(len(image), FACTORY_SIZE)
        for secret in (auth.encode(), self.args["psk"], self.args["hmac_key"], self.args["key"]):
            self.assertNotIn(secret, image)

    def cli(self, root, output, *options, check=True):
        for name in ("cert", "key", "hmac_key", "ssid", "psk"):
            (root / name).write_bytes(self.args[name])
        return subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools/provision.py"),
                "--host",
                RP,
                "--cert",
                "cert",
                "--key",
                "key",
                "--hmac-key",
                "hmac_key",
                "--router",
                self.args["router"],
                "--ssid-file",
                "ssid",
                "--wifi-password-file",
                "psk",
                "--output",
                str(output),
                *options,
            ],
            cwd=root,
            check=check,
            capture_output=True,
        )

    def test_disable_bootstrap(self):
        with tempfile.TemporaryDirectory(prefix="espkm-disabled-") as td:
            root = Path(td)
            (root / "agent").write_text(self.args["agent"])
            (root / "old").write_text(self.args["bootstrap"])
            cmd = ("--disable-bootstrap", "--agent-file", "agent")
            out = root / "disabled"
            for conflict in (("--generation", "1"), ("--bootstrap-file", "old")):
                proc = self.cli(root, out, *cmd, *conflict, check=False)
                self.assertEqual(proc.returncode, 2)
                self.assertFalse(out.exists())
            proc = self.cli(root, out, *cmd)
            self.assertIn(b"bootstrap disabled", proc.stdout)
            self.assertEqual({p.name for p in out.iterdir()}, {"agent.token", "factory.bin"})
            self.assertEqual((out / "agent.token").read_text().strip(), self.args["agent"])
            image = (out / "factory.bin").read_bytes()
            self.assertEqual(len(image), FACTORY_SIZE)
            # Identical inputs still get a fresh discarded boot_hash.
            self.cli(root, root / "again", *cmd)
            self.assertNotEqual(image, (root / "again/factory.bin").read_bytes())

    def test_cli_permissions_encryption_and_safe_renewal(self):
        with tempfile.TemporaryDirectory(prefix="espkm-check-provision-") as td:
            root = Path(td)
            out = root / "before"

            def run(path, *options, check=True):
                return self.cli(root, path, "--generation", "1", *options, check=check)

            proc = run(out)
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o700)
            self.assertEqual(
                {p.name for p in out.iterdir()}, {"agent.token", "bootstrap.token", "factory.bin"}
            )
            for p in out.iterdir():
                self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
            image = (out / "factory.bin").read_bytes()
            self.assertEqual(len(image), FACTORY_SIZE)
            tokens = [
                (out / filename).read_bytes().strip()
                for filename in ("agent.token", "bootstrap.token")
            ]
            self.assertNotEqual(*tokens)
            for value in (
                *tokens,
                *(hashlib.sha256(t).digest() for t in tokens),
                self.args["key"],
                self.args["hmac_key"],
                self.args["psk"],
                self.args["ssid"],
            ):
                self.assertNotIn(value, proc.stdout + proc.stderr)
                self.assertNotIn(value, image)
            # A second run refuses to overwrite the existing directory.
            self.assertNotEqual(run(out, check=False).returncode, 0)
            self.assertEqual((out / "factory.bin").read_bytes(), image)
            self.assertNotEqual(run(ROOT, check=False).returncode, 0)
            renewed = root / "after"
            run(
                renewed,
                "--agent-file",
                "before/agent.token",
                "--bootstrap-file",
                "before/bootstrap.token",
            )
            for token in ("agent.token", "bootstrap.token"):
                self.assertEqual((out / token).read_bytes(), (renewed / token).read_bytes())


if __name__ == "__main__":
    unittest.main(verbosity=2)
