import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from hig.config import load_config
from hig.setup_flow import Setup, doctor, normalize, write_setup


class SetupTests(unittest.TestCase):
    def setUp(self):
        self._socket = os.environ.pop("HIG_SOCKET", None)
        self._config = os.environ.pop("HIG_CONFIG", None)
        self._key = os.environ.pop("LEVANTO_API_KEY", None)

    def tearDown(self):
        self._restore("HIG_SOCKET", self._socket)
        self._restore("HIG_CONFIG", self._config)
        self._restore("LEVANTO_API_KEY", self._key)

    @staticmethod
    def _restore(name, value):
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

    def test_unattended_setup_writes_none_and_does_not_clobber(self):
        path = Path(os.environ.get("TMPDIR", "/tmp")) / "hig-setup-none.toml"
        path.unlink(missing_ok=True)
        sock = str(path.with_suffix(".sock"))
        try:
            first = write_setup(Setup(socket=sock), path)
            self.assertTrue(first["created"])
            self.assertEqual(first["backend"], "none")
            cfg = load_config(path)
            self.assertEqual(cfg["decider"]["backend"], "none")
            self.assertEqual(cfg["socket"], sock)
            self.assertEqual(cfg["progress"]["min_interval"], 15)

            path.write_text(path.read_text().replace('backend = "none"', 'backend = "kev"'))
            second = write_setup(Setup(backend="sage"), path)
            self.assertFalse(second["created"])
            self.assertEqual(load_config(path)["decider"]["backend"], "kev")

            forced = write_setup(Setup("kev", socket=sock), path, force=True)
            self.assertTrue(forced["created"])
            kev = load_config(path)["decider"]
            self.assertEqual(kev["backend"], "kev")
            self.assertEqual(kev["kev"]["model"], "kev-latest")
            self.assertTrue(kev["kev"]["base_url"].startswith("http://127.0.0.1:8009"))
        finally:
            path.unlink(missing_ok=True)

    def test_incomplete_backend_is_refused(self):
        with self.assertRaises(ValueError):
            normalize(Setup("strands"))
        with self.assertRaises(ValueError):
            normalize(Setup("jev"))
        with self.assertRaises(ValueError):
            normalize(Setup("nope"))
        ready = normalize(Setup("strands", model="decider-1"))
        self.assertEqual(ready.model, "decider-1")
        self.assertEqual(ready.base_url, "http://127.0.0.1:8010")

    def test_doctor_on_defaults_and_on_sage_without_a_key(self):
        missing = Path(os.environ.get("TMPDIR", "/tmp")) / "hig-doctor-missing.toml"
        missing.unlink(missing_ok=True)
        os.environ["HIG_SOCKET"] = str(missing.with_suffix(".sock"))
        report = doctor(missing)
        self.assertTrue(report["ok"])
        self.assertFalse(report["config_exists"])
        self.assertEqual(report["backend"], "none")
        self.assertFalse(report["daemon_up"])

        path = Path(os.environ.get("TMPDIR", "/tmp")) / "hig-doctor-sage.toml"
        try:
            write_setup(Setup("sage", socket=os.environ["HIG_SOCKET"]), path, force=True)
            checked = doctor(path)
            self.assertFalse(checked["ok"])
            self.assertEqual(checked["backend"], "sage")
            self.assertFalse(checked["api_key_set"])
            self.assertTrue(any("LEVANTO_API_KEY" in note for note in checked["notes"]))
        finally:
            path.unlink(missing_ok=True)

    def test_cli_setup_json_for_an_agent(self):
        path = Path(os.environ.get("TMPDIR", "/tmp")) / "hig-setup-cli.toml"
        path.unlink(missing_ok=True)
        env = os.environ.copy()
        env["HIG_CONFIG"] = str(path)
        env.pop("LEVANTO_API_KEY", None)
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "hig", "setup", "--backend", "none", "--json"],
                capture_output=True, text=True, env=env, cwd=str(Path(__file__).resolve().parents[1]),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["created"])
            self.assertEqual(payload["backend"], "none")
            self.assertTrue(path.exists())
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
