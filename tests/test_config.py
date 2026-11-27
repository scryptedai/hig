import os
import unittest
from pathlib import Path

from hig.config import load_config


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self._socket = os.environ.pop("HIG_SOCKET", None)

    def tearDown(self):
        if self._socket is None:
            os.environ.pop("HIG_SOCKET", None)
        else:
            os.environ["HIG_SOCKET"] = self._socket

    def test_missing_file_uses_defaults(self):
        cfg = load_config(Path("/tmp/hig-missing-config.toml"))
        self.assertTrue(cfg["socket"].endswith("/.hig/hig.sock"))
        self.assertEqual(cfg["buffer_bytes"], 4_000_000)
        self.assertEqual(cfg["progress"]["stale_after"], 20)
        self.assertEqual(cfg["decider"]["backend"], "none")

    def test_toml_merges_over_defaults_and_socket_env_wins(self):
        path = Path(os.environ.get("TMPDIR", "/tmp")) / "hig-config-test.toml"
        path.write_text(
            "\n".join([
                'socket = "/tmp/custom.sock"',
                "buffer_bytes = 1000",
                "",
                "[progress]",
                "stale_after = 5",
                "",
                "[decider]",
                'backend = "kev"',
                "",
                "[hooks.on_exit]",
                'url = "http://127.0.0.1:9/hig"',
                "",
            ])
        )
        try:
            cfg = load_config(path)
            self.assertEqual(cfg["socket"], "/tmp/custom.sock")
            self.assertEqual(cfg["buffer_bytes"], 1000)
            self.assertEqual(cfg["progress"]["stale_after"], 5)
            self.assertEqual(cfg["progress"]["min_interval"], 15)
            self.assertEqual(cfg["decider"]["backend"], "kev")
            self.assertEqual(cfg["hooks"]["on_exit"]["url"], "http://127.0.0.1:9/hig")

            os.environ["HIG_SOCKET"] = "~/hig-override.sock"
            over = load_config(path)
            self.assertTrue(over["socket"].endswith("/hig-override.sock"))
            self.assertFalse(over["socket"].startswith("~"))
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
