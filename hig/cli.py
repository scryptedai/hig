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
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from .client import call, ensure_daemon


def _print(obj):
    print(json.dumps(obj, indent=2, default=str))


async def _main(a):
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
            print(f"{s['job']}  {s['summary']:<50}  {' '.join(s['argv'])[:60]}")


def main():
    commands = {"daemon", "run", "status", "tail", "wait", "input", "kill", "ls", "-h", "--help"}
    args = sys.argv[1:]
    if not args:
        args = ["ls"]                      # bare `hig`: how's everything going?
    elif args[0] not in commands:
        args = ["status", *args]           # `hig <job>`: how's that one going?
    ap = argparse.ArgumentParser(prog="hig", description="how's it going?")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("daemon")
    r = sub.add_parser("run")
    r.add_argument("--hint")
    r.add_argument("--notify", help="URL to POST on exit/attention")
    r.add_argument("--on-exit", help="shell command run on exit/attention (payload on stdin)")
    r.add_argument("--watch", type=float, default=30)
    r.add_argument("--no-pty", action="store_true")
    r.add_argument("argv", nargs=argparse.REMAINDER)
    s = sub.add_parser("status")
    s.add_argument("job")
    s.add_argument("--infer", default="auto", choices=["auto", "always", "never"])
    s.add_argument("-v", "--verbose", action="store_true", help="full status JSON")
    t = sub.add_parser("tail")
    t.add_argument("job")
    t.add_argument("-f", "--follow", action="store_true")
    w = sub.add_parser("wait")
    w.add_argument("job")
    w.add_argument("--timeout", type=float, default=300)
    w.add_argument("--until", default="exit", choices=["exit", "attention", "output"])
    i = sub.add_parser("input")
    i.add_argument("job")
    i.add_argument("text")
    k = sub.add_parser("kill")
    k.add_argument("job")
    k.add_argument("--signal", default="TERM")
    sub.add_parser("ls")
    sys.exit(asyncio.run(_main(ap.parse_args(args))) or 0)


if __name__ == "__main__":
    main()
