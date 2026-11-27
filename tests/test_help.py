import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class HelpTests(unittest.TestCase):
    def test_help_lists_commands_and_points_at_the_manual(self):
        proc = subprocess.run(
            [sys.executable, "-m", "hig", "help"],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        text = proc.stdout
        self.assertIn("how's it going?", text)
        for name in ("setup", "doctor", "run", "wait", "tail", "input", "kill", "history"):
            self.assertIn(name, text)
        self.assertIn("man hig", text)

    def test_help_for_one_command(self):
        proc = subprocess.run(
            [sys.executable, "-m", "hig", "help", "run"],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--hint", proc.stdout)
        self.assertIn("--no-pty", proc.stdout)

    def test_help_is_not_a_job_id(self):
        proc = subprocess.run(
            [sys.executable, "-m", "hig", "help"],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertNotIn("no such job", proc.stderr)
        self.assertNotIn("daemon did not start", proc.stderr)

    def test_man_page_names_the_command(self):
        page = (ROOT / "man" / "hig.1").read_text()
        self.assertIn(".TH HIG 1", page)
        self.assertIn("how's it going?", page)
        self.assertIn(".SH COMMANDS", page)


if __name__ == "__main__":
    unittest.main()
