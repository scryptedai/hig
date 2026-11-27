import asyncio
import json
import os
import shlex
import tempfile
import time
import unittest
from pathlib import Path

from hig.deciders import Answer
from hig.daemon import Daemon
from hig.history import History, history_file
from hig.logs import format_history_entry


class ScriptedDecider:
    name = "scripted"
    max_state_chars = 4000

    async def decide(self, state, questions):
        return {
            "phase": Answer("phase", "choice", choice="waiting_for_input", confidence=0.9,
                            distribution={"waiting_for_input": 0.9}),
            "progress": Answer("progress", "scale", expectation=1.0, confidence=0.4),
            "needs_input": Answer("needs_input", "yesno", probability=0.95),
            "erroring": Answer("erroring", "yesno", probability=0.02),
        }


async def rpc(path: str, method: str, params: dict | None = None) -> dict:
    reader, writer = await asyncio.open_unix_connection(path)
    try:
        writer.write(json.dumps({"id": 7, "method": method, "params": params or {}}).encode() + b"\n")
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), 2)
    finally:
        writer.close()
        await writer.wait_closed()
    return json.loads(line)


class DaemonTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        jobs = root / "jobs"
        jobs.mkdir()
        self.daemon = Daemon({
            "socket": str(root / "hig.sock"),
            "jobs_dir": str(jobs),
            "buffer_bytes": 100_000,
            "progress": {"stale_after": 0, "min_interval": 0, "stall_after": 120},
            "decider": {"backend": "none"},
            "hooks": {},
        })

    async def asyncTearDown(self):
        for job in list(self.daemon.jobs.values()):
            if job.running:
                try:
                    job.send_signal("KILL")
                except (ProcessLookupError, OSError):
                    pass
            try:
                await asyncio.wait_for(job.done.wait(), 2)
            except asyncio.TimeoutError:
                pass
            for task in job._tasks:
                task.cancel()
            if job._tasks:
                await asyncio.gather(*job._tasks, return_exceptions=True)
            if job.server is not None:
                job.server.close()
                await job.server.wait_closed()
        await self.daemon._http.aclose()
        self.tmp.cleanup()

    async def _run(self, argv, **extra):
        params = {"argv": argv, "pty": False, "watch": None}
        params.update(extra)
        started = await self.daemon.run(params)
        return self.daemon.jobs[started["job"]]

    async def test_run_wait_and_clean_output(self):
        job = await self._run(["python3", "-c", "print('hello-hig'); print('\\x1b[31mred\\x1b[0m')"])
        result = await self.daemon.wait(job, {"until": "exit", "timeout": 5, "infer": "never"})
        self.assertFalse(result["timed_out"])
        self.assertEqual(result["status"]["exit_code"], 0)
        self.assertIn("code 0", result["status"]["summary"])
        text = job.output()["data"]
        self.assertIn("hello-hig", text)
        self.assertIn("red", text)
        self.assertNotIn("\x1b", text)

    async def test_explicit_progress_and_exit_hook(self):
        hook_path = Path(self.tmp.name) / "hook.json"
        script = (
            "import json;"
            "print(json.dumps({'progress': 0.25, 'message': 'batch 1'}));"
            "print(json.dumps({'done': 8, 'total': 10, 'message': 'batch 2'}))"
        )
        job = await self._run(
            ["python3", "-c", script],
            hooks={"on_exit": {"cmd": f"cat > {shlex.quote(str(hook_path))}"}},
        )
        await self.daemon.wait(job, {"until": "exit", "timeout": 5, "infer": "never"})
        snap = job.progress.snapshot()
        self.assertEqual(snap["source"], "explicit")
        self.assertEqual(snap["fraction"], 0.8)
        self.assertEqual(job.progress.last_message, "batch 2")

        deadline = time.time() + 2
        body = ""
        while time.time() < deadline:
            if hook_path.exists() and hook_path.stat().st_size:
                body = hook_path.read_text()
                break
            await asyncio.sleep(0.05)
        payload = json.loads(body)
        self.assertEqual(payload["event"], "on_exit")
        self.assertEqual(payload["job"], job.id)
        self.assertEqual(payload["exit_code"], 0)

    async def test_input_unblocks_a_reader(self):
        script = (
            "print('ready', flush=True);"
            "import sys;"
            "print('got ' + sys.stdin.readline().strip(), flush=True)"
        )
        job = await self._run(["python3", "-c", script])
        deadline = time.time() + 3
        while time.time() < deadline and "ready" not in job.output()["data"]:
            await asyncio.sleep(0.05)
        self.assertIn("ready", job.output()["data"])
        await job.write_input("hello\n")
        result = await self.daemon.wait(job, {"until": "exit", "timeout": 5, "infer": "never"})
        self.assertEqual(result["status"]["exit_code"], 0)
        self.assertIn("got hello", job.output()["data"])

    async def test_attention_when_the_model_says_it_is_waiting(self):
        self.daemon.decider = ScriptedDecider()
        job = await self._run(
            ["python3", "-c", "print('Password:', flush=True); import time; time.sleep(30)"],
            watch=0.2,
        )
        deadline = time.time() + 3
        reason = None
        while time.time() < deadline:
            reason = (await job.status(infer="never"))["attention"]
            if reason:
                break
            await asyncio.sleep(0.05)
        self.assertEqual(reason, "waiting_for_input")

    async def test_signal_and_job_socket(self):
        job = await self._run(["sleep", "30"])
        status = await rpc(job.socket_path, "status", {"infer": "never"})
        self.assertEqual(status["id"], 7)
        self.assertEqual(status["result"]["job"], job.id)
        self.assertEqual(status["result"]["state"], "running")
        self.assertIn("running", status["result"]["summary"])

        denied = await rpc(job.socket_path, "run", {"argv": ["true"]})
        self.assertIn("PermissionError", denied["error"])

        listed = await self.daemon.dispatch("list", {}, None)
        self.assertEqual([row["job"] for row in listed], [job.id])

        with self.assertRaises(RuntimeError):
            await self.daemon.dispatch("forget", {"job": job.id}, None)

        job.send_signal("TERM")
        result = await self.daemon.wait(job, {"until": "exit", "timeout": 3, "infer": "never"})
        self.assertEqual(result["status"]["exit_code"], -15)
        self.assertIn("signal 15", result["status"]["summary"])

    async def test_history_keeps_a_quiet_exit_and_a_log_file(self):
        quiet = await self._run(["python3", "-c", "import time; time.sleep(0.05)"])
        await self.daemon.wait(quiet, {"until": "exit", "timeout": 5, "infer": "never"})

        log_path = Path(self.tmp.name) / "app.log"
        script = (
            "import sys, time\n"
            "p = sys.argv[1]\n"
            "f = open(p, 'w')\n"
            "f.write('stored\\n')\n"
            "f.flush()\n"
            "print('hello from the job', flush=True)\n"
            "print('INFO serving', flush=True)\n"
            "print('logging to ' + p, flush=True)\n"
            "time.sleep(1.5)\n"
        )
        noisy = await self._run(["python3", "-c", script, str(log_path)])
        result = await self.daemon.wait(noisy, {"until": "exit", "timeout": 5, "infer": "never"})
        self.assertEqual(result["status"]["exit_code"], 0)
        real_log = os.path.realpath(log_path)
        self.assertEqual(result["status"]["logs"], [real_log])

        store = History(history_file(self.daemon.cfg), keep=20)
        rows = {row["job"]: row for row in store.load()}
        self.assertEqual(rows[quiet.id]["tail"], "")
        self.assertIn("code 0", rows[quiet.id]["summary"])
        quiet_text = format_history_entry(rows[quiet.id])
        self.assertTrue(quiet_text.rstrip().endswith(rows[quiet.id]["summary"]))

        self.assertIn("hello from the job", rows[noisy.id]["tail"])
        self.assertEqual(rows[noisy.id]["logs"], [real_log])
        shown = format_history_entry(rows[noisy.id])
        self.assertLess(shown.index("hello from the job"), shown.index(rows[noisy.id]["summary"]))
        self.assertTrue(shown.rstrip().endswith(rows[noisy.id]["summary"]))
        self.assertIn(f"log: {real_log}", shown)

        listed = await self.daemon.dispatch("list", {}, None)
        noisy_row = next(row for row in listed if row["job"] == noisy.id)
        self.assertEqual(noisy_row["logs"], [real_log])


if __name__ == "__main__":
    unittest.main()
