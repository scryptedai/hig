"""The last few finished jobs, kept on disk so they outlive the live board."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .config import DEFAULTS


def history_file(cfg: dict) -> Path:
    raw = cfg.get("history_path")
    if raw:
        return Path(raw).expanduser()
    return Path(cfg["socket"]).expanduser().parent / "history.json"


def history_settings(cfg: dict) -> tuple[int, int]:
    raw = cfg.get("history") or {}
    base = DEFAULTS["history"]
    return int(raw.get("keep", base["keep"])), int(raw.get("tail_lines", base["tail_lines"]))


class History:
    def __init__(self, path: Path, keep: int = 20):
        self.path = path
        self.keep = keep

    def load(self) -> list[dict]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(data, list):
            return []
        return [row for row in data if isinstance(row, dict)]

    def append(self, record: dict) -> None:
        rows = [row for row in self.load() if row.get("job") != record.get("job")]
        rows.append(record)
        if self.keep > 0:
            rows = rows[-self.keep:]
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(rows, indent=2) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def list(self, n: int | None = None) -> list[dict]:
        rows = self.load()
        if n is not None and n >= 0:
            rows = rows[-n:]
        return list(reversed(rows))

    def get(self, job: str) -> dict:
        rows = self.load()
        exact = [row for row in rows if row.get("job") == job]
        if exact:
            return exact[-1]
        pref = [row for row in rows if str(row.get("job", "")).startswith(job)]
        if len(pref) == 1:
            return pref[0]
        if not pref:
            raise KeyError(f"no such job in history: {job}")
        raise KeyError(f"ambiguous job in history: {job}")
