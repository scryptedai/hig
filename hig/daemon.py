"""hig daemon.

Wraps arbitrary processes and exposes them over Unix sockets speaking newline-delimited
JSON-RPC: {"id": 1, "method": "status", "params": {...}}  ->  {"id": 1, "result": {...}}

  control socket  ~/.hig/hig.sock      all methods, pass "job" in params
  job socket      ~/.hig/jobs/<id>.sock     same methods, "job" is implied

Methods: ping, run, list, status, output, wait, input, signal, forget, history
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import pty
import signal
import struct
import termios
import time
import uuid
from pathlib import Path

import httpx

from .config import load_config
from .deciders import build_decider
from .history import History, history_file, history_settings
from .logs import (
    classify, declared_logs, last_lines, logs_from_open_files, logs_in_text,
)
from .progress import ProgressTracker, build_state, clean_text, infer_with_model

try:
    import psutil
except ImportError:  # process stats are optional
    psutil = None

log = logging.getLogger("hig")


def _make_ctty():  # runs in the child: new session, PTY becomes the controlling terminal
    os.setsid()
    try:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    except OSError:
        pass


class Job:
    def __init__(self, daemon: "Daemon", jid: str, argv: list[str], cwd: str | None,
                 env: dict | None, use_pty: bool, hint: str | None, hooks: dict, watch: float | None):
        self.d, self.id, self.argv, self.cwd, self.env = daemon, jid, argv, cwd, env
        self.use_pty, self.hint, self.hooks, self.watch = use_pty, hint, hooks, watch
        self.buf, self.base = bytearray(), 0           # ring buffer; base = offset of buf[0]
        self.progress = ProgressTracker()
        self.new_output, self.done, self.attention = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.started = time.time()
        self.ended: float | None = None
        self.last_output = self.started
        self.exit_code: int | None = None
        self.proc: asyncio.subprocess.Process | None = None
        self.master: int | None = None
        self.stats: dict = {}
        self._stats_prev = None
        self.inference: dict | None = None
        self._infer_lock = asyncio.Lock()
        self.attention_reason: str | None = None
        self.log_files: list[str] = []
        self._output_is_log = False
        self.socket_path = str(Path(daemon.cfg["jobs_dir"]) / f"{jid}.sock")
        self.server: asyncio.base_events.Server | None = None
        self._tasks: list[asyncio.Task] = []

    @property
    def running(self) -> bool:
        return self.exit_code is None

    # --- lifecycle -------------------------------------------------------
    async def start(self):
        self._seed_logs()
        env = {**os.environ, "PYTHONUNBUFFERED": "1", **(self.env or {})}
        if self.use_pty:
            master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
            self.proc = await asyncio.create_subprocess_exec(
                *self.argv, cwd=self.cwd, env=env, stdin=slave, stdout=slave, stderr=slave,
                preexec_fn=_make_ctty)
            os.close(slave)
            os.set_blocking(master, False)
            self.master = master
            asyncio.get_running_loop().add_reader(master, self._on_pty_readable)
            pump = None
        else:
            self.proc = await asyncio.create_subprocess_exec(
                *self.argv, cwd=self.cwd, env=env, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                start_new_session=True)
            pump = asyncio.create_task(self._pump_pipe())
        self._tasks += [asyncio.create_task(self._reap(pump)), asyncio.create_task(self._sampler())]
        if self.watch:
            self._tasks.append(asyncio.create_task(self._watcher()))

    def _on_pty_readable(self):
        try:
            data = os.read(self.master, 65536)
        except BlockingIOError:
            return
        except OSError:  # EIO once the child side is fully closed
            data = b""
        if data:
            self._append(data)
        else:
            asyncio.get_running_loop().remove_reader(self.master)

    async def _pump_pipe(self):
        while chunk := await self.proc.stdout.read(65536):
            self._append(chunk)

    def _append(self, data: bytes):
        self.buf += data
        overflow = len(self.buf) - self.d.cfg["buffer_bytes"]
        if overflow > 0:
            del self.buf[:overflow]
            self.base += overflow
        self.progress.feed(data)
        self.last_output = time.time()
        if self.attention_reason:  # output resumed; clear attention so it can re-fire later
            self.attention_reason = None
            self.attention = asyncio.Event()
        self._kick()

    def _kick(self):
        ev, self.new_output = self.new_output, asyncio.Event()
        ev.set()

    async def _reap(self, pump: asyncio.Task | None):
        code = await self.proc.wait()
        if self.master is not None:
            await asyncio.sleep(0.05)
            while True:  # drain whatever the child wrote before exiting
                try:
                    data = os.read(self.master, 65536)
                except OSError:
                    break
                if not data:
                    break
                self._append(data)
            try:
                asyncio.get_running_loop().remove_reader(self.master)
            except Exception:
                pass
            os.close(self.master)
        elif pump:
            await pump
        self.exit_code, self.ended = code, time.time()
        self.done.set()
        self.attention.set()
        self._kick()
        status = await self.status(infer="never")
        self.d.remember(self, status)
        await self.d.fire_hook(self, "on_exit", status)

    def _seed_logs(self):
        env = {**os.environ, **(self.env or {})}
        paths, on_output = declared_logs(self.argv, env, self.cwd)
        self._add_logs(paths)
        self._output_is_log = self._output_is_log or on_output

    def _add_logs(self, paths: list[str]):
        for path in paths:
            if path not in self.log_files:
                self.log_files.append(path)

    def _note_open_logs(self):
        if not psutil or not self.proc or not self.proc.pid:
            return
        try:
            root = psutil.Process(self.proc.pid)
            procs = [root] + root.children(recursive=True)
        except (psutil.Error, OSError):
            return
        found: list[str] = []
        for proc in procs:
            try:
                found.extend(logs_from_open_files(proc.open_files()))
            except (psutil.Error, OSError):
                pass
        self._add_logs(found)

    def log_view(self, text: str | None = None) -> dict:
        """File logs found so far, or the fact that the log is the job's own output."""
        if text is None:
            text = self.tail_text(8000)
        cwd = self.cwd or os.getcwd()
        mentioned, on_output = logs_in_text(text, cwd)
        self._add_logs(mentioned)
        self._output_is_log = self._output_is_log or on_output
        logs, source = classify(self.log_files, self._output_is_log)
        return {"logs": logs, "log_source": source}

    async def _sampler(self):
        ticks = 0
        while self.running:
            self._note_open_logs()
            if ticks % 5 == 0:
                self._sample()
            ticks += 1
            await asyncio.sleep(1)

    def _sample(self):
        if not psutil or not self.proc:
            return
        try:
            root = psutil.Process(self.proc.pid)
            procs = [root] + root.children(recursive=True)
        except (psutil.Error, OSError):
            return
        cpu = rss = written = 0.0
        for p in procs:
            try:
                t = p.cpu_times()
                cpu += t.user + t.system
                rss += p.memory_info().rss
                if hasattr(p, "io_counters"):
                    written += p.io_counters().write_bytes
            except psutil.Error:
                pass
        now = time.time()
        stats = {"processes": len(procs), "rss_mb": round(rss / 1e6, 1), "cpu_seconds": round(cpu, 1)}
        if self._stats_prev:
            dt = now - self._stats_prev[0]
            stats["cpu_pct_recent"] = round(100 * (cpu - self._stats_prev[1]) / dt, 1)
            if written:
                stats["write_kb_s"] = round((written - self._stats_prev[2]) / dt / 1024, 1)
        self._stats_prev = (now, cpu, written)
        self.stats = stats

    async def _watcher(self):
        stall_after = self.d.cfg["progress"]["stall_after"]
        while self.running:
            await asyncio.sleep(self.watch)
            if not self.running:
                break
            st = await self.status(infer="auto")
            m = self.inference or {}
            reason = None
            if (m.get("needs_input") or 0) >= 0.7:
                reason = "waiting_for_input"
            elif m.get("phase") in ("stalled", "failing", "waiting_for_input") and (m.get("phase_confidence") or 0) >= 0.3:
                reason = m["phase"]
            elif (m.get("erroring") or 0) >= 0.8:
                reason = "failing"
            elif not self.d.decider and st["idle_for"] > stall_after and self.stats.get("cpu_pct_recent", 100) < 2:
                reason = "stalled"
            if reason and reason != self.attention_reason:
                self.attention_reason = reason
                self.attention.set()
                await self.d.fire_hook(self, "on_attention", {**st, "attention": reason})

    # --- queries ---------------------------------------------------------
    def tail_text(self, chars: int) -> str:
        return clean_text(bytes(self.buf[-chars * 2:]).decode("utf-8", "replace"))[-chars:]

    async def infer(self, force: bool = False) -> None:
        dec = self.d.decider
        if not dec or not self.running:
            return
        pcfg = self.d.cfg["progress"]
        async with self._infer_lock:
            age = time.time() - (self.inference or {}).get("at", 0)
            if age < (2 if force else pcfg["min_interval"]):
                return
            info = {
                "command": " ".join(self.argv), "cwd": self.cwd or os.getcwd(),
                "what it should do (from caller)": self.hint,
                "elapsed_seconds": round(time.time() - self.started),
                "seconds_since_last_output": round(time.time() - self.last_output),
                "last structured message": self.progress.last_message,
                **{f"proc_{k}": v for k, v in self.stats.items()},
            }
            state = build_state(info, self.tail_text(dec.max_state_chars), dec.max_state_chars)
            self.inference = await infer_with_model(dec, state)

    async def status(self, infer: str = "auto") -> dict:
        now = time.time()
        snap = self.progress.snapshot()
        if infer != "never" and self.running and self.d.decider:
            stale = snap is None or snap["age"] > self.d.cfg["progress"]["stale_after"]
            if infer == "always" or stale:
                await self.infer(force=infer == "always")
        st = {
            "job": self.id, "argv": self.argv, "pid": self.proc.pid if self.proc else None,
            "state": "running" if self.running else "exited", "exit_code": self.exit_code,
            "elapsed": round((self.ended or now) - self.started, 1),
            "idle_for": round(now - self.last_output, 1),
            "output_end": self.base + len(self.buf),
            "progress": snap, "process": self.stats, "attention": self.attention_reason,
            "socket": self.socket_path, **self.log_view(),
        }
        if self.inference:
            st["model"] = {**self.inference, "age": round(now - self.inference["at"], 1)}
        st["summary"] = self._summary(st)
        return st

    def _summary(self, st: dict) -> str:
        if not self.running:
            how = f"signal {-self.exit_code}" if self.exit_code < 0 else f"code {self.exit_code}"
            return f"exited with {how} after {st['elapsed']}s"
        parts = [f"running {st['elapsed']}s"]
        p, m = st["progress"], st.get("model") or {}
        if p and p["age"] < 60:
            parts.append(f"{p['fraction']:.0%} ({p['source']})")
        elif "progress_fraction" in m:
            parts.append(f"~{m['progress_fraction']:.0%} (model estimate)")
        if m.get("phase"):
            parts.append(f"phase={m['phase']}")
        if st["attention"]:
            parts.append(f"NEEDS ATTENTION: {st['attention']}")
        if st["idle_for"] > 10:
            parts.append(f"silent {st['idle_for']:.0f}s")
        return ", ".join(parts)

    def output(self, since: int = 0, max_bytes: int = 16_000, clean: bool = True) -> dict:
        dropped = max(0, self.base - since)
        since = max(since, self.base)
        chunk = bytes(self.buf[since - self.base: since - self.base + max_bytes])
        text = chunk.decode("utf-8", "replace")
        end = since + len(chunk)
        return {"data": clean_text(text) if clean else text, "next": end, "dropped": dropped,
                "eof": not self.running and end == self.base + len(self.buf)}

    async def write_input(self, text: str):
        if not self.running:
            raise RuntimeError("process has exited")
        if self.master is not None:
            os.write(self.master, text.encode())
        else:
            self.proc.stdin.write(text.encode())
            await self.proc.stdin.drain()

    def send_signal(self, sig: str | int):
        num = sig if isinstance(sig, int) else getattr(signal, "SIG" + sig.upper().removeprefix("SIG"))
        if self.running:
            os.killpg(self.proc.pid, num)  # whole process group, so children go too


class Daemon:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.jobs: dict[str, Job] = {}
        self.decider = build_decider(cfg["decider"])
        self._http = httpx.AsyncClient(timeout=5)

    async def serve(self):
        sock = Path(self.cfg["socket"])
        sock.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        Path(self.cfg["jobs_dir"]).mkdir(parents=True, exist_ok=True, mode=0o700)
        sock.unlink(missing_ok=True)
        server = await asyncio.start_unix_server(lambda r, w: self._client(r, w, None),
                                                 path=str(sock), limit=1 << 22)
        os.chmod(sock, 0o600)
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()
        for s in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(s, stop.set)
        log.info("listening on %s (decider: %s)", sock, self.decider.name if self.decider else "none")
        async with server:
            await stop.wait()
        for job in self.jobs.values():
            try:
                job.send_signal("TERM")
            except ProcessLookupError:
                pass
            Path(job.socket_path).unlink(missing_ok=True)
        sock.unlink(missing_ok=True)

    async def _client(self, reader, writer, bound: str | None):
        try:
            while line := await reader.readline():
                req: dict = {}
                try:
                    req = json.loads(line)
                    result = await self.dispatch(req.get("method", ""), req.get("params") or {}, bound)
                    resp = {"id": req.get("id"), "result": result}
                except Exception as e:
                    resp = {"id": req.get("id"), "error": f"{type(e).__name__}: {e}"}
                writer.write(json.dumps(resp, default=str).encode() + b"\n")
                await writer.drain()
        except (ConnectionResetError, BrokenPipeError):
            pass
        finally:
            writer.close()

    def _job(self, params: dict, bound: str | None) -> Job:
        jid = bound or params.get("job")
        if jid not in self.jobs:
            raise KeyError(f"no such job: {jid}")
        return self.jobs[jid]

    async def dispatch(self, method: str, p: dict, bound: str | None):
        if method == "ping":
            return {"ok": True, "decider": self.decider.name if self.decider else None}
        if method == "run":
            if bound:
                raise PermissionError("run is only available on the control socket")
            return await self.run(p)
        if method == "list":
            return [await j.status(infer="never") for j in self.jobs.values()]
        if method == "history":
            return self._history(p)
        job = self._job(p, bound)
        if method == "status":
            return await job.status(p.get("infer", "auto"))
        if method == "output":
            return job.output(p.get("since", 0), p.get("max_bytes", 16_000), p.get("clean", True))
        if method == "wait":
            return await self.wait(job, p)
        if method == "input":
            await job.write_input(p["text"])
            return {"ok": True}
        if method == "signal":
            job.send_signal(p.get("signal", "TERM"))
            return {"ok": True}
        if method == "forget":
            if job.running:
                raise RuntimeError("job still running; signal it first")
            if job.server:
                job.server.close()
            Path(job.socket_path).unlink(missing_ok=True)
            del self.jobs[job.id]
            return {"ok": True}
        raise ValueError(f"unknown method: {method}")

    async def run(self, p: dict) -> dict:
        argv = p["argv"]
        if isinstance(argv, str):
            argv = ["/bin/sh", "-c", argv]
        jid = uuid.uuid4().hex[:8]
        hooks = {**self.cfg.get("hooks", {}), **(p.get("hooks") or {})}
        job = Job(self, jid, argv, p.get("cwd"), p.get("env"), p.get("pty", True),
                  p.get("hint"), hooks, p.get("watch"))
        await job.start()
        job.server = await asyncio.start_unix_server(lambda r, w: self._client(r, w, jid),
                                                     path=job.socket_path, limit=1 << 22)
        os.chmod(job.socket_path, 0o600)
        self.jobs[jid] = job
        return {"job": jid, "pid": job.proc.pid, "socket": job.socket_path}

    async def wait(self, job: Job, p: dict) -> dict:
        until = p.get("until", "exit")          # exit | output | attention
        timeout = float(p.get("timeout", 30))
        since = p.get("since")
        if until == "output" and since is not None and job.base + len(job.buf) > since:
            ev = None                            # already have newer output
        elif until == "output":
            ev = job.new_output if job.running else None
        elif until == "attention":
            ev = job.attention
        else:
            ev = job.done
        timed_out = False
        if ev is not None and not ev.is_set():
            try:
                await asyncio.wait_for(ev.wait(), timeout)
            except asyncio.TimeoutError:
                timed_out = True
        return {"timed_out": timed_out, "status": await job.status(p.get("infer", "auto"))}

    def remember(self, job: Job, status: dict):
        try:
            keep, tail_lines = history_settings(self.cfg)
            text = clean_text(bytes(job.buf[-65536:]).decode("utf-8", "replace"))
            view = job.log_view(text)
            status["logs"] = view["logs"]
            status["log_source"] = view["log_source"]
            History(history_file(self.cfg), keep).append({
                "job": job.id,
                "argv": job.argv,
                "hint": job.hint,
                "cwd": job.cwd,
                "started": job.started,
                "ended": job.ended,
                "exit_code": job.exit_code,
                "elapsed": status.get("elapsed"),
                "summary": status.get("summary"),
                "tail": last_lines(text, tail_lines),
                "logs": view["logs"],
                "log_source": view["log_source"],
            })
        except Exception as e:
            log.warning("history for job %s failed: %s", job.id, e)

    def _history(self, p: dict):
        keep, _ = history_settings(self.cfg)
        store = History(history_file(self.cfg), keep)
        job = p.get("job")
        if job:
            return store.get(job)
        n = p.get("n")
        return store.list(None if n is None else int(n))

    async def fire_hook(self, job: Job, name: str, payload: dict):
        hook = job.hooks.get(name)
        if not hook:
            return
        body = {"event": name, **payload}
        try:
            if hook.get("url"):
                await self._http.post(hook["url"], json=body)
            if hook.get("cmd"):
                env = {**os.environ, "PW_EVENT": name, "PW_JOB": job.id,
                       "PW_EXIT_CODE": "" if job.exit_code is None else str(job.exit_code)}
                proc = await asyncio.create_subprocess_shell(hook["cmd"], env=env,
                                                             stdin=asyncio.subprocess.PIPE)
                await proc.communicate(json.dumps(body, default=str).encode())
        except Exception as e:
            log.warning("hook %s for job %s failed: %s", name, job.id, e)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(Daemon(load_config()).serve())


if __name__ == "__main__":
    main()
