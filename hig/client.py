from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from .config import load_config


async def call(method: str, params: dict | None = None, socket_path: str | None = None,
               timeout: float | None = None):
    path = socket_path or load_config()["socket"]
    reader, writer = await asyncio.open_unix_connection(path, limit=1 << 24)
    try:
        writer.write(json.dumps({"id": 1, "method": method, "params": params or {}}).encode() + b"\n")
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout)
    finally:
        writer.close()
    resp = json.loads(line)
    if "error" in resp:
        raise RuntimeError(resp["error"])
    return resp["result"]


async def ensure_daemon() -> None:
    """Start the daemon in the background if nothing answers on the control socket."""
    cfg = load_config()
    try:
        await call("ping", timeout=2)
        return
    except (OSError, RuntimeError, asyncio.TimeoutError):
        pass
    log_path = Path(cfg["socket"]).parent / "daemon.log"
    log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(log_path, "ab") as log:
        subprocess.Popen([sys.executable, "-m", "hig.daemon"], stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, start_new_session=True, env=os.environ.copy())
    for _ in range(50):
        await asyncio.sleep(0.1)
        try:
            await call("ping", timeout=1)
            return
        except (OSError, RuntimeError, asyncio.TimeoutError):
            continue
    raise RuntimeError(f"hig daemon did not start; see {log_path}")
