"""MCP server: gives any agent the same run/status/wait semantics for every tool.

Register with your agent as a stdio server:  python -m hig.mcp_server
"""
from __future__ import annotations

try:  # mcp >= 2
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from .client import call, ensure_daemon

mcp = _Server("hig")
MAX_WAIT = 110  # stay under typical MCP client tool timeouts


async def _call(method: str, params: dict, timeout: float | None = None):
    await ensure_daemon()
    return await call(method, params, timeout=timeout)


@mcp.tool()
async def run_process(command: list[str] | str, cwd: str | None = None, hint: str | None = None,
                      notify_url: str | None = None, notify_cmd: str | None = None,
                      watch_seconds: float | None = 30, use_pty: bool = True) -> dict:
    """Start a command in the background and return immediately with a job id.

    command: argv list, or a shell string. hint: one sentence on what the command should
    accomplish (e.g. "migrates ~1200 rows"); it improves model-based progress estimates.
    notify_url / notify_cmd: called on exit and when the job needs attention (stalled,
    waiting for input, failing). watch_seconds: how often to check for those conditions.
    use_pty: keep True unless the tool emits machine-readable stdout that a terminal would garble.
    """
    hooks = {}
    if notify_url or notify_cmd:
        h = {k: v for k, v in (("url", notify_url), ("cmd", notify_cmd)) if v}
        hooks = {"on_exit": h, "on_attention": h}
    return await _call("run", {"argv": command, "cwd": cwd, "hint": hint, "hooks": hooks,
                               "watch": watch_seconds, "pty": use_pty})


@mcp.tool()
async def process_status(job: str, infer: str = "auto") -> dict:
    """Current state, progress and a one-line summary. infer: auto (ask the decision model only
    when the output has no fresh progress signal), always, or never."""
    return await _call("status", {"job": job, "infer": infer})


@mcp.tool()
async def process_output(job: str, since: int = 0, max_bytes: int = 8000) -> dict:
    """Output from byte offset `since` (ANSI stripped). Pass back `next` to read incrementally."""
    return await _call("output", {"job": job, "since": since, "max_bytes": max_bytes})


@mcp.tool()
async def wait_process(job: str, timeout_seconds: float = 60, until: str = "exit",
                       since: int | None = None) -> dict:
    """Block until the job exits, needs attention, or produces new output, or the timeout passes.
    until: exit | attention | output (with `since`, returns as soon as output passes that offset).
    Prefer this over polling status in a loop."""
    t = min(timeout_seconds, MAX_WAIT)
    return await _call("wait", {"job": job, "timeout": t, "until": until, "since": since},
                       timeout=t + 30)


@mcp.tool()
async def send_input(job: str, text: str) -> dict:
    """Type into the process (include a trailing newline to press Enter)."""
    return await _call("input", {"job": job, "text": text})


@mcp.tool()
async def stop_process(job: str, signal: str = "TERM") -> dict:
    """Send a signal (TERM, INT, KILL, ...) to the job's whole process group."""
    return await _call("signal", {"job": job, "signal": signal})


@mcp.tool()
async def list_processes() -> list:
    """All jobs this daemon knows about, without calling the decision model.

    When a job is writing a log file, `logs` names it. `log_source` is `file`, `output`
    (the log is the job's own output), or `none`.
    """
    return await _call("list", {})


@mcp.tool()
async def process_history(job: str | None = None, n: int | None = None) -> dict | list:
    """Recent finished jobs. With a job id, the last lines before exit and hig's report.

    The report is the end of the record. `logs` is where the process wrote its log file.
    `log_source` `output` means those lines are the log. Do not search the filesystem.
    """
    params: dict = {}
    if job:
        params["job"] = job
    if n is not None:
        params["n"] = n
    return await _call("history", params)


def main():
    mcp.run()


if __name__ == "__main__":
    main()
