import os
import unittest

from hig.history import History
from hig.logs import (
    canonical, classify, declared_logs, format_history_entry, format_history_list,
    last_lines, logs_from_open_files, logs_in_text,
)


class _Open:
    def __init__(self, path, mode=""):
        self.path = path
        self.mode = mode


class LogDetectionTests(unittest.TestCase):
    def test_flag_and_env_name_a_log_file(self):
        paths, on_output = declared_logs(
            ["server", "--log-file", "logs/app.log", "--log=stdout"],
            {"LOG_PATH": "/var/log/demo.log"},
            "/work",
        )
        self.assertTrue(on_output)
        self.assertEqual(paths, [canonical("/work/logs/app.log"), canonical("/var/log/demo.log")])

    def test_output_mentions_a_path_or_is_the_log(self):
        files, on_output = logs_in_text("logging to ./run.log\nINFO ready\n", "/work")
        self.assertEqual(files, [canonical("/work/run.log")])
        self.assertTrue(on_output)
        nothing, quiet = logs_in_text("hello\n", "/work")
        self.assertEqual(nothing, [])
        self.assertFalse(quiet)

    def test_open_files_keep_logs_being_written(self):
        found = logs_from_open_files([
            _Open("/var/log/app.log", "w"),
            _Open("/var/log/syslog", "r"),
            _Open("/usr/lib/python3.12/os.py", "r"),
            _Open("/tmp/jobs/abc.sock", "u"),
            _Open("/tmp/project/logs/debug.txt", "a"),
        ])
        self.assertEqual(found, [canonical("/var/log/app.log"), canonical("/tmp/project/logs/debug.txt")])

    def test_a_file_wins_over_output(self):
        logs, source = classify(["/var/log/app.log"], True)
        self.assertEqual((logs, source), (["/var/log/app.log"], "file"))
        logs, source = classify([], True)
        self.assertEqual(source, "output")
        logs, source = classify([], False)
        self.assertEqual(source, "none")

    def test_tail_keeps_the_last_lines(self):
        text = "\n".join(f"line {i}" for i in range(10)) + "\n"
        self.assertEqual(last_lines(text, 2), "line 8\nline 9")
        self.assertEqual(last_lines("\n\n", 5), "")


class HistoryFormatTests(unittest.TestCase):
    def test_entry_with_output_ends_in_the_report(self):
        text = format_history_entry({
            "job": "abc123",
            "argv": ["make"],
            "summary": "exited with code 2 after 3.0s",
            "tail": "gcc: error: x.c\nmake: *** [all] Error 1",
            "logs": ["/tmp/build.log"],
            "log_source": "file",
        })
        self.assertLess(text.index("gcc: error"), text.index("log: /tmp/build.log"))
        self.assertTrue(text.rstrip().endswith("exited with code 2 after 3.0s"))

    def test_entry_without_output_is_the_report(self):
        text = format_history_entry({
            "job": "abc123",
            "argv": ["sleep", "1"],
            "summary": "exited with code 0 after 1.0s",
            "tail": "",
            "logs": [],
            "log_source": "none",
        })
        self.assertNotIn("log:", text)
        self.assertTrue(text.rstrip().endswith("exited with code 0 after 1.0s"))

    def test_output_log_is_named(self):
        text = format_history_list([{
            "job": "abc123",
            "argv": ["server"],
            "summary": "exited with code 0 after 2.0s",
            "logs": [],
            "log_source": "output",
        }])
        self.assertIn("log: this output", text)

    def test_history_keeps_the_newest(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            store = History(Path(tmp) / "history.json", keep=2)
            for i in range(3):
                store.append({"job": f"j{i}", "summary": str(i)})
            self.assertEqual([row["job"] for row in store.load()], ["j1", "j2"])
            self.assertEqual(store.list()[0]["job"], "j2")
            with self.assertRaises(KeyError):
                store.get("j")
            self.assertEqual(store.get("j1")["summary"], "1")


if __name__ == "__main__":
    unittest.main()
