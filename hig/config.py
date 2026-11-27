from __future__ import annotations

import os
import tomllib
from pathlib import Path


def config_path() -> Path:
    """Config file path. HIG_CONFIG wins; otherwise ~/.config/hig/config.toml."""
    return Path(os.environ.get("HIG_CONFIG", "~/.config/hig/config.toml")).expanduser()

DEFAULTS = {
    "socket": "~/.hig/hig.sock",
    "jobs_dir": "~/.hig/jobs",
    "buffer_bytes": 4_000_000,     # per-job output ring buffer
    "progress": {
        "stale_after": 20,         # s without explicit/heuristic progress before asking the model
        "min_interval": 15,        # s between model calls per job (auto mode)
        "stall_after": 120,        # s of silence + idle CPU => stalled (heuristic, no model)
    },
    "decider": {"backend": "none"},
    "hooks": {},                   # default on_exit / on_attention for every job
    "history": {
        "keep": 20,                # finished jobs remembered after they leave the board
        "tail_lines": 40,          # lines of output kept from just before exit
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path: Path | None = None) -> dict:
    path = config_path() if path is None else path
    cfg = DEFAULTS
    if path.exists():
        cfg = _merge(DEFAULTS, tomllib.loads(path.read_text()))
    if os.environ.get("HIG_SOCKET"):
        cfg = {**cfg, "socket": os.environ["HIG_SOCKET"]}
    cfg["socket"] = str(Path(cfg["socket"]).expanduser())
    cfg["jobs_dir"] = str(Path(cfg["jobs_dir"]).expanduser())
    return cfg
