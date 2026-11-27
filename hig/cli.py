"""hig: "how's it going?"

  hig                      list jobs with one-line summaries
  hig JOB                  how's that one going? (status summary; -v for full JSON)
  hig daemon
  hig run [--hint TEXT] [--notify URL] [--on-exit CMD] [--watch S] [--no-pty] -- CMD ...
  hig status JOB [--infer auto|always|never]
  hig tail JOB [-f]
  hig wait JOB [--timeout S] [--until exit|attention|output]
  hig input JOB TEXT
  hig kill JOB [--signal TERM]
  hig ls
  hig history [JOB]
  hig setup [--backend none|kev|strands|jev|systemone|sage] [--json]
  hig doctor [--json]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from .client import call, ensure_daemon
from .logs import format_history_entry, format_history_list, log_note
from .setup_flow import Setup, format_doctor, format_setup, write_setup, doctor as run_doctor


def _print(obj):
    print(json.dumps(obj, indent=2, default=str))


def _ask(prompt: str, default: str | None = None) -> str:
    shown = f" [{default}]" if default else ""
    print(f"{prompt}{shown}: ", end="", file=sys.stderr, flush=True)
    try:
        answer = input().strip()
    except EOFError:
        answer = ""
    return answer or (default or "")


def _setup(a) -> int:
    """Write a config. No terminal and no flags means backend none, which runs as-is."""
    from .setup_flow import BACKENDS, BACKEND_FIELDS

    backend = a.backend
    if backend is None:
        if sys.stdin.isatty() and not a.json:
            backend = _ask("Decision model (none, kev, strands, jev, systemone, sage)", "none")
        else:
            backend = "none"
    backend = backend.strip().lower()
    fields = BACKEND_FIELDS.get(backend, {})
    base_url, model, key_env = a.base_url, a.model, a.api_key_env
    interactive = sys.stdin.isatty() and not a.json and backend != "none"
    if interactive:
        if base_url is None and "base_url" in fields:
            base_url = _ask("Base URL", fields.get("base_url") or "")
        if model is None and "model" in fields:
            model = _ask("Model name", fields.get("model") or "")
        if key_env is None and fields.get("api_key_env"):
            key_env = _ask("Environment variable that holds the API key", fields["api_key_env"])
    try:
        result = write_setup(Setup(backend, base_url, model, key_env), force=a.force)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        print("Backends: " + ", ".join(BACKENDS), file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(result))
    else:
        print(format_setup(result))
    return 0


def _doctor(a) -> int:
    result = run_doctor()
    if a.json:
        print(json.dumps(result))
    else:
        print(format_doctor(result))
    return 0 if result["ok"] else 1


async def _main(a):
    if a.cmd == "setup":
        return _setup(a)
    if a.cmd == "doctor":
        return _doctor(a)
    if a.cmd == "daemon":
        from .daemon import main
        return main()
    await ensure_daemon()
    if a.cmd == "run":
        argv = a.argv[1:] if a.argv and a.argv[0] == "--" else a.argv
        hook = {k: v for k, v in (("url", a.notify), ("cmd", a.on_exit)) if v}
        hooks = {"on_exit": hook, "on_attention": hook} if hook else {}
        _print(await call("run", {"argv": argv, "hint": a.hint, "hooks": hooks,
                                  "watch": a.watch, "pty": not a.no_pty}))
    elif a.cmd == "status":
        st = await call("status", {"job": a.job, "infer": a.infer})
        if a.verbose:
            _print(st)
        else:
            print(st["summary"])
            note = log_note(st.get("logs") or [], st.get("log_source") or "none")
            if note:
                print(note)
            if st["state"] == "running" and st["progress"]:
                print(f"  {st['progress']['detail']}")
    elif a.cmd == "tail":
        since = 0
        while True:
            r = await call("output", {"job": a.job, "since": since})
            sys.stdout.write(r["data"])
            sys.stdout.flush()
            since = r["next"]
            if not a.follow or r["eof"]:
                break
            await call("wait", {"job": a.job, "until": "output", "since": since,
                                "timeout": 30, "infer": "never"})
    elif a.cmd == "wait":
        r = await call("wait", {"job": a.job, "timeout": a.timeout, "until": a.until},
                       timeout=a.timeout + 30)
        print(r["status"]["summary"])
        code = r["status"]["exit_code"]
        return 124 if r["timed_out"] else (code if code is not None else 0)
    elif a.cmd == "input":
        _print(await call("input", {"job": a.job, "text": a.text + "\n"}))
    elif a.cmd == "kill":
        _print(await call("signal", {"job": a.job, "signal": a.signal}))
    elif a.cmd == "ls":
        jobs = await call("list")
        if not jobs:
            print("nothing running")
        for s in jobs:
            note = log_note(s.get("logs") or [], s.get("log_source") or "none")
            extra = f"  {note}" if note else ""
            print(f"{s['job']}  {s['summary']:<50}  {' '.join(s['argv'])[:60]}{extra}")
    elif a.cmd == "history":
        params = {}
        if a.job:
            params["job"] = a.job
        if a.n is not None:
            params["n"] = a.n
        try:
            result = await call("history", params)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if a.json:
            _print(result)
        elif a.job:
            print(format_history_entry(result), end="")
        else:
            print(format_history_list(result))


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="hig",
        description="hig - how's it going? Wrap a process and ask how it is going.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "With no arguments, list every job. hig JOB is hig status JOB.\n"
            "hig help and hig help COMMAND show this text. The manual is man hig."
        ),
    )
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")

    sub.add_parser("daemon", help="run the daemon in the foreground")

    setup = sub.add_parser("setup", help="write ~/.config/hig/config.toml")
    setup.add_argument("--backend", choices=["none", "kev", "strands", "jev", "systemone", "sage"],
                       help="decision model. none uses the command's own output")
    setup.add_argument("--base-url", help="model server, for kev, strands, jev, or systemone")
    setup.add_argument("--model", help="model name on that server")
    setup.add_argument("--api-key-env",
                       help="env var that holds the key; the key is not written to the file")
    setup.add_argument("--force", action="store_true", help="replace an existing config")
    setup.add_argument("--json", action="store_true", help="print one JSON object and do not prompt")

    doctor = sub.add_parser("doctor", help="check config, keys, and whether the daemon is up")
    doctor.add_argument("--json", action="store_true", help="print one JSON object")

    run = sub.add_parser("run", help="start a command and return its job id")
    run.add_argument("--hint", help="one sentence on what the command should accomplish")
    run.add_argument("--notify", help="URL to POST on exit and on attention")
    run.add_argument("--on-exit", help="shell command run on exit and on attention; JSON on stdin")
    run.add_argument("--watch", type=float, default=30, metavar="SECONDS",
                     help="how often to check for attention (default 30; 0 disables)")
    run.add_argument("--no-pty", action="store_true",
                     help="pipe stdout instead of a terminal; use for machine-readable output")
    run.add_argument("argv", nargs=argparse.REMAINDER, metavar="-- COMMAND",
                     help="the command to run; pass it after --")

    status = sub.add_parser("status", help="print one job's summary")
    status.add_argument("job", help="job id")
    status.add_argument("--infer", default="auto", choices=["auto", "always", "never"],
                        help="when to ask the decision model (default auto)")
    status.add_argument("-v", "--verbose", action="store_true", help="print the full status JSON")

    tail = sub.add_parser("tail", help="print a job's output")
    tail.add_argument("job", help="job id")
    tail.add_argument("-f", "--follow", action="store_true", help="keep printing as output arrives")

    wait = sub.add_parser("wait", help="block until the job exits, needs attention, or prints")
    wait.add_argument("job", help="job id")
    wait.add_argument("--timeout", type=float, default=300, metavar="SECONDS",
                      help="give up after this many seconds (default 300); exit status 124")
    wait.add_argument("--until", default="exit", choices=["exit", "attention", "output"],
                      help="exit, attention (exit, stall, failure, or a prompt), or output")

    inp = sub.add_parser("input", help="type a line into the job")
    inp.add_argument("job", help="job id")
    inp.add_argument("text", help="text to send; a newline is added")

    kill = sub.add_parser("kill", help="signal the job's whole process group")
    kill.add_argument("job", help="job id")
    kill.add_argument("--signal", default="TERM", help="signal name without SIG (default TERM)")

    sub.add_parser("ls", help="list every job")

    hist = sub.add_parser("history", help="recent finished jobs, their final output, and where the logs are")
    hist.add_argument("job", nargs="?", help="job id; omit to list the recent jobs")
    hist.add_argument("-n", type=int, default=None, metavar="N",
                      help="how many recent jobs to list (default 20, the number kept)")
    hist.add_argument("--json", action="store_true", help="print JSON")
    return ap


def main():
    commands = {"daemon", "run", "status", "tail", "wait", "input", "kill", "ls",
                "history", "setup", "doctor", "help", "-h", "--help"}
    args = sys.argv[1:]
    if args and args[0] == "help":
        args = (args[1:] + ["--help"]) if len(args) > 1 else ["--help"]
    if not args:
        args = ["ls"]                      # bare `hig`: how's everything going?
    elif args[0] not in commands:
        args = ["status", *args]           # `hig <job>`: how's that one going?
    sys.exit(asyncio.run(_main(_parser().parse_args(args))) or 0)


if __name__ == "__main__":
    main()
