"""Where a job's logs actually are, and how a history entry is shown.

A process either writes a log file, logs on its own output, or prints nothing
worth calling a log. Callers point at the file, or at the output, and stop there.
"""
from __future__ import annotations

import os
import re

LOG_FLAGS = (
    "--log", "--log-file", "--logfile", "--log-path", "--log-dir", "--log-directory",
    "--error-log", "--access-log",
)
ENV_KEYS = ("LOG_FILE", "LOGFILE", "LOG_PATH")
STDOUT_WORDS = {"stdout", "stderr", "console", "terminal", "null", "none", "-"}

_MENTION = re.compile(
    r"(?i)\b(?:log(?:ging|s)?(?:\s+file)?|writing\s+logs?)\s+(?:to|at|in|:)\s+[\"']?([^\s\"']+)"
)
_PATH = re.compile(r"(?<![\w@])((?:~/|\./|\.\./|/)[^\s\"'`<>|]+\.log(?:\.\d+)?)")
_LOG_LINE = re.compile(
    r"(?im)^(?:"
    r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s+\S|"
    r"\[?(?:DEBUG|INFO|WARN(?:ING)?|ERROR|CRITICAL|FATAL)\]?[:\s]"
    r")"
)


def _clean_token(token: str) -> str | None:
    token = token.strip().strip("\"'").rstrip(".,;:)")
    if not token or "://" in token or token.startswith("//"):
        return None
    return token


def _is_path(token: str) -> bool:
    return token.startswith(("/", "~", "./", "../")) or "/" in token or token.endswith(".log")


def looks_like_log_path(path: str) -> bool:
    """A path a process is writing that is a log, not a source file or a device."""
    if path.startswith(("/dev/", "/proc/", "/sys/")) or path.endswith(".sock"):
        return False
    name = os.path.basename(path)
    if name.endswith(".log") or ".log." in name:
        return True
    return "log" in path.split(os.sep) or "logs" in path.split(os.sep)


def canonical(path: str) -> str:
    """One absolute path, with symlinks such as macOS /var resolved."""
    path = os.path.normpath(os.path.expanduser(path))
    try:
        return os.path.realpath(path)
    except OSError:
        return path


def resolve_path(token: str, cwd: str | None) -> str:
    token = os.path.expanduser(token)
    if not os.path.isabs(token):
        token = os.path.join(cwd or os.getcwd(), token)
    return canonical(token)


def declared_logs(argv: list[str], env: dict | None, cwd: str | None) -> tuple[list[str], bool]:
    """Paths named as logs on the command line or in the environment.

    The second value is true when the declaration says the log is stdout or stderr.
    """
    tokens: list[str] = []
    for i, arg in enumerate(argv):
        for flag in LOG_FLAGS:
            if arg == flag and i + 1 < len(argv):
                tokens.append(argv[i + 1])
            elif arg.startswith(flag + "="):
                tokens.append(arg.split("=", 1)[1])
    for key in ENV_KEYS:
        if env and env.get(key):
            tokens.append(env[key])
    paths: list[str] = []
    on_output = False
    for raw in tokens:
        token = _clean_token(raw)
        if not token:
            continue
        if token.lower() in STDOUT_WORDS:
            on_output = True
            continue
        paths.append(resolve_path(token, cwd))
    return _unique(paths), on_output


def logs_in_text(text: str, cwd: str | None) -> tuple[list[str], bool]:
    """Log paths mentioned in output, and whether the output itself is a log."""
    paths: list[str] = []
    on_output = False
    for match in _MENTION.finditer(text):
        token = _clean_token(match.group(1))
        if not token:
            continue
        if token.lower() in STDOUT_WORDS:
            on_output = True
            continue
        if _is_path(token):
            paths.append(resolve_path(token, cwd))
    for match in _PATH.finditer(text):
        token = _clean_token(match.group(1))
        if token:
            paths.append(resolve_path(token, cwd))
    return _unique(paths), on_output or bool(_LOG_LINE.search(text))


def logs_from_open_files(files) -> list[str]:
    """Open files that look like logs. Read-only opens are skipped when the mode is known."""
    found: list[str] = []
    for item in files:
        path = getattr(item, "path", None)
        mode = getattr(item, "mode", "") or ""
        if not path or not looks_like_log_path(path):
            continue
        if mode and not any(mark in mode for mark in ("w", "a", "+", "u")):
            continue
        found.append(canonical(path))
    return _unique(found)


def classify(files: list[str], output_is_log: bool) -> tuple[list[str], str]:
    files = _unique(files)
    if files:
        return files, "file"
    if output_is_log:
        return [], "output"
    return [], "none"


def last_lines(text: str, n: int) -> str:
    lines = text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines or n <= 0:
        return ""
    return "\n".join(lines[-n:])


def log_note(logs: list[str], source: str) -> str:
    if logs:
        return "log: " + ", ".join(logs)
    if source == "output":
        return "log: this output"
    return ""


def format_history_entry(rec: dict) -> str:
    """Pre-exit tail, or nothing, then hig's report. The report is always last."""
    argv = " ".join(rec.get("argv") or [])
    tail = (rec.get("tail") or "").rstrip("\n")
    report = rec.get("summary") or ""
    note = log_note(rec.get("logs") or [], rec.get("log_source") or "none")
    ending = f"{note}\n{report}" if note else report
    head = f"{rec.get('job', '')}\n{argv}".rstrip()
    if tail:
        return f"{head}\n\n{tail}\n\n{ending}\n"
    return f"{head}\n\n{ending}\n"


def format_history_list(recs: list[dict]) -> str:
    if not recs:
        return "no history"
    lines = []
    for rec in recs:
        note = log_note(rec.get("logs") or [], rec.get("log_source") or "none")
        extra = f"  {note}" if note else ""
        argv = " ".join(rec.get("argv") or [])[:60]
        lines.append(f"{rec.get('job', '')}  {rec.get('summary', ''):<50}  {argv}{extra}")
    return "\n".join(lines)


def _unique(paths: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for path in paths:
        if path and path not in seen:
            seen.add(path)
            out.append(path)
    return out
