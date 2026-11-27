"""Write and check ~/.config/hig/config.toml.

`hig setup` is safe to run unattended: with no flags and no terminal it writes
a working config that uses no decision model. Pass flags, or answer the
prompts, to point it at Kev, Strands, Jev, another System One server, or Sage.
"""
from __future__ import annotations

import importlib.util
import json
import os
import socket
from dataclasses import dataclass

from .config import config_path, load_config
from .deciders import DEFAULT_KEY_ENV, SYSTEM_ONE_BACKENDS

BACKENDS = ("none", "kev", "strands", "jev", "systemone", "sage")

# Defaults an unattended `hig setup --backend ...` can finish on its own.
# An empty model or base_url means the caller has to supply one.
BACKEND_FIELDS = {
    "kev": {
        "base_url": "http://127.0.0.1:8009",
        "model": "kev-latest",
        "max_state_chars": 24_000,
    },
    "strands": {"base_url": "http://127.0.0.1:8010", "model": ""},
    "jev": {"base_url": "", "model": "jev-latest", "api_key_env": "TYPESAFE_API_KEY"},
    "systemone": {"base_url": "http://127.0.0.1:8011", "model": ""},
    "sage": {"api_key_env": "LEVANTO_API_KEY"},
}


@dataclass
class Setup:
    backend: str = "none"
    base_url: str | None = None
    model: str | None = None
    api_key_env: str | None = None
    max_state_chars: int | None = None
    socket: str = "~/.hig/hig.sock"
    jobs_dir: str = "~/.hig/jobs"


def _toml_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _blank(value) -> bool:
    return value is None or str(value).strip() in ("", "CHANGE-ME")


def normalize(spec: Setup) -> Setup:
    """Fill defaults and reject a backend that cannot start the daemon."""
    backend = spec.backend
    if backend not in BACKENDS:
        known = ", ".join(BACKENDS)
        raise ValueError(f"unknown backend {backend!r}; expected one of: {known}")
    if backend == "none":
        return spec
    fields = BACKEND_FIELDS[backend]
    base_url = spec.base_url if spec.base_url is not None else fields.get("base_url")
    model = spec.model if spec.model is not None else fields.get("model")
    key_env = spec.api_key_env or fields.get("api_key_env") or DEFAULT_KEY_ENV.get(backend)
    chars = spec.max_state_chars if spec.max_state_chars is not None else fields.get("max_state_chars")
    if backend in SYSTEM_ONE_BACKENDS:
        missing = [name for name, value in (("base_url", base_url), ("model", model)) if _blank(value)]
        if missing:
            flags = " ".join(f"--{name.replace('_', '-')} VALUE" for name in missing)
            raise ValueError(f"{backend} needs {', '.join(missing)}. Pass {flags}.")
    if backend == "sage" and _blank(key_env):
        raise ValueError("sage needs --api-key-env (default LEVANTO_API_KEY)")
    return Setup(backend, base_url or None, model or None, key_env, chars, spec.socket, spec.jobs_dir)


def render_config(spec: Setup) -> str:
    spec = normalize(spec)
    lines = [
        "# hig configuration. Rewrite with `hig setup`, or edit this file.",
        "# Path: ~/.config/hig/config.toml, or wherever HIG_CONFIG points.",
        "# HIG_SOCKET overrides the socket below for a single command.",
        "",
        f"socket = {_toml_str(spec.socket)}",
        f"jobs_dir = {_toml_str(spec.jobs_dir)}",
        "buffer_bytes = 4_000_000",
        "",
        "[progress]",
        "stale_after = 20      # seconds without a progress line before a model is asked",
        "min_interval = 15     # minimum seconds between model calls for one job",
        "stall_after = 120     # no model: silence this long, with idle CPU, counts as stalled",
        "",
        "# Hooks run for every job. A url is POSTed JSON. A cmd reads that JSON on stdin.",
        "# PW_EVENT, PW_JOB, and PW_EXIT_CODE are set for a cmd.",
        "# [hooks.on_attention]",
        '# cmd = "notify-send hig \\"$PW_JOB needs attention\\""',
        "",
        "[decider]",
        f"backend = {_toml_str(spec.backend)}   # none | kev | strands | jev | systemone | sage",
        "",
    ]
    if spec.backend == "none":
        lines += [
            "# No model. Progress comes from JSON fields, percentages, and x/y counters.",
            "# Attention is a long silence plus idle CPU (stall_after).",
            "#",
            "# To add a model later, run `hig setup --force --backend kev` (or sage, jev, ...).",
            "",
        ]
    elif spec.backend in SYSTEM_ONE_BACKENDS:
        lines += [
            f"[decider.{spec.backend}]",
            f"base_url = {_toml_str(spec.base_url or '')}",
            f"model = {_toml_str(spec.model or '')}",
        ]
        if spec.max_state_chars:
            lines.append(f"max_state_chars = {int(spec.max_state_chars)}")
        if spec.api_key_env:
            lines.append(f"api_key_env = {_toml_str(spec.api_key_env)}")
        lines.append("")
    elif spec.backend == "sage":
        lines += [
            "[decider.sage]",
            f"api_key_env = {_toml_str(spec.api_key_env or 'LEVANTO_API_KEY')}",
            "# base_url = \"https://sage.levanto.ai\"",
            "",
        ]
        if spec.base_url:
            lines[-2] = f"base_url = {_toml_str(spec.base_url)}"
    return "\n".join(lines)


def write_setup(spec: Setup, path=None, force: bool = False) -> dict:
    """Write the config. An existing file is left alone unless force is set."""
    path = config_path() if path is None else path
    spec = normalize(spec)
    if path.exists() and not force:
        current = load_config(path)
        return {
            "ok": True,
            "created": False,
            "config": str(path),
            "backend": current["decider"].get("backend", "none"),
            "notes": ["left the existing config in place; pass --force to replace it"],
        }
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(render_config(spec))
    os.chmod(path, 0o600)
    notes = _backend_notes(spec.backend, spec.api_key_env)
    return {
        "ok": True,
        "created": True,
        "config": str(path),
        "backend": spec.backend,
        "notes": notes,
    }


def _installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def _backend_notes(backend: str, key_env: str | None) -> list[str]:
    notes = []
    if backend == "sage" and not _installed("levanto"):
        notes.append("Sage needs the extra installed: pip install 'hig[sage]'")
    env_name = key_env or DEFAULT_KEY_ENV.get(backend)
    if env_name and not os.environ.get(env_name):
        if backend == "sage":
            notes.append(f"export {env_name} before starting the daemon; Sage refuses to start without it")
        elif backend == "jev":
            notes.append(f"export {env_name} if that server requires a key")
    if not _installed("mcp"):
        notes.append("hig-mcp needs the extra installed: pip install 'hig[mcp]'")
    return notes


def _report(**kwargs) -> dict:
    base = {
        "ok": False,
        "config": "",
        "config_exists": False,
        "backend": None,
        "api_key_env": None,
        "api_key_set": None,
        "socket": None,
        "mcp_installed": _installed("mcp"),
        "sage_installed": _installed("levanto"),
        "daemon_up": False,
        "daemon_decider": None,
        "notes": [],
    }
    base.update(kwargs)
    return base


def doctor(path=None) -> dict:
    """Report whether this machine can run hig. Does not start the daemon."""
    path = config_path() if path is None else path
    exists = path.exists()
    try:
        cfg = load_config(path)
    except (OSError, ValueError) as exc:
        return _report(config=str(path), config_exists=exists,
                       notes=[f"config could not be read: {exc}"])
    backend = cfg["decider"].get("backend", "none")
    sub = cfg["decider"].get(backend, {}) if isinstance(cfg["decider"].get(backend), dict) else {}
    key_env = None
    if backend != "none":
        key_env = sub.get("api_key_env") or DEFAULT_KEY_ENV.get(backend)
    notes: list[str] = []
    ok = True
    if not exists:
        notes.append("no config file yet; defaults are in effect (backend none). Run `hig setup` to write one.")
    if backend not in BACKENDS:
        ok = False
        notes.append(f"unknown backend {backend!r}")
    elif backend in SYSTEM_ONE_BACKENDS:
        missing = [name for name in ("base_url", "model") if _blank(sub.get(name))]
        if missing:
            ok = False
            notes.append(f"[decider.{backend}] needs {', '.join(missing)}")
    elif backend == "sage":
        if not _installed("levanto"):
            ok = False
            notes.append("Sage is selected and the levanto package is not installed (pip install 'hig[sage]')")
        env_name = key_env or "LEVANTO_API_KEY"
        if not os.environ.get(env_name):
            ok = False
            notes.append(f"{env_name} is not set")
    if key_env and backend == "jev" and not os.environ.get(key_env):
        notes.append(f"{key_env} is not set; the daemon will still start and send a placeholder key")
    if not _installed("mcp"):
        notes.append("mcp extra is not installed; `hig` works, `hig-mcp` does not")

    daemon = _ping(cfg["socket"])
    return _report(
        ok=ok,
        config=str(path),
        config_exists=exists,
        backend=backend,
        api_key_env=key_env,
        api_key_set=(bool(os.environ.get(key_env)) if key_env else None),
        socket=cfg["socket"],
        daemon_up=daemon is not None,
        daemon_decider=None if daemon is None else (daemon.get("result") or {}).get("decider"),
        notes=notes,
    )


def _ping(sock_path: str):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.4)
            sock.connect(sock_path)
            sock.sendall(b'{"id":1,"method":"ping"}\n')
            buf = b""
            while b"\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
            if not buf:
                return None
            return json.loads(buf.split(b"\n", 1)[0])
    except OSError:
        return None
    except json.JSONDecodeError:
        return {"result": {}}


def format_setup(result: dict) -> str:
    if result["created"]:
        lines = [f"Wrote {result['config']}", f"backend: {result['backend']}"]
    else:
        lines = [f"Config already at {result['config']} (backend {result['backend']})."]
    lines.extend(result.get("notes") or [])
    if result["created"]:
        lines.append("Next: hig doctor")
    return "\n".join(lines)


def format_doctor(result: dict) -> str:
    state = "ok" if result["ok"] else "not ready"
    daemon = "running" if result["daemon_up"] else "not running (it starts on the first hig command)"
    lines = [
        state,
        f"config: {result['config']}" + ("" if result["config_exists"] else " (file not written)"),
        f"backend: {result['backend']}",
        f"socket: {result['socket']}",
        f"daemon: {daemon}",
    ]
    if result.get("api_key_env"):
        flag = "set" if result["api_key_set"] else "not set"
        lines.append(f"{result['api_key_env']}: {flag}")
    lines.extend(result.get("notes") or [])
    return "\n".join(lines)
