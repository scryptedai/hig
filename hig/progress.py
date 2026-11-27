"""Progress extraction, cheapest layer first.

1. explicit  - JSON lines carrying progress fields ({"progress": 0.4}, {"done": 3, "total": 9}, ...)
2. heuristic - percentages, "x/y" counters, tqdm-style bars (including \\r redraws)
3. model     - a decision model reads the output tail plus process signals; only called
               when layers 1-2 have nothing fresh, and rate-limited per job.
"""
from __future__ import annotations

import json
import re
import time

from .deciders import Decider, Question

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
PCT = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s?%")
FRAC = re.compile(r"(?<![\w/.:-])(\d{1,9})\s?/\s?(\d{1,9})(?![\w/.:-])")

FRACTION_KEYS = ("progress", "fraction", "percent", "pct", "percentage")
DONE_KEYS = ("done", "completed", "current", "processed", "step", "n", "i")
TOTAL_KEYS = ("total", "steps", "of", "count", "n_total")
MESSAGE_KEYS = ("message", "msg", "status", "phase", "stage", "event")


def clean_text(s: str) -> str:
    """Strip ANSI and collapse carriage-return redraws to their final state."""
    s = ANSI.sub("", s)
    lines = []
    for line in s.split("\n"):
        if "\r" in line:
            parts = [p for p in line.split("\r") if p.strip()]
            line = parts[-1] if parts else ""
        lines.append(line)
    return "\n".join(lines)


def _as_fraction(v, percent_hint: bool) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if percent_hint or v > 1:
        v = v / 100
    return v if 0 <= v <= 1 else None


def fraction_from_obj(obj: dict) -> float | None:
    for k in FRACTION_KEYS:
        if k in obj:
            v = obj[k]
            if isinstance(v, dict):  # {"progress": {"current": 3, "total": 9}}
                f = fraction_from_obj(v)
            else:
                f = _as_fraction(v, percent_hint=k.startswith("perc") or k == "pct")
            if f is not None:
                return f
    done = next((obj[k] for k in DONE_KEYS if isinstance(obj.get(k), (int, float))), None)
    total = next((obj[k] for k in TOTAL_KEYS if isinstance(obj.get(k), (int, float))), None)
    if done is not None and total and 0 <= done <= total:
        return done / total
    return None


class ProgressTracker:
    def __init__(self):
        self._partial = ""
        self.explicit: tuple[float, float, str] | None = None   # (fraction, at, detail)
        self.heuristic: tuple[float, float, str] | None = None
        self.last_message: str | None = None
        self.explicit_seen = False

    def feed(self, data: bytes) -> None:
        text = self._partial + ANSI.sub("", data.decode("utf-8", "replace"))
        parts = re.split(r"[\r\n]", text)
        self._partial = parts.pop()[-4096:]
        for line in parts:
            self._line(line.strip())
        if self._partial.strip():  # a live progress bar usually sits in the unterminated tail
            self._line(self._partial.strip())

    def _line(self, line: str) -> None:
        if not line:
            return
        now = time.time()
        if line[0] == "{" and line[-1] == "}":
            try:
                obj = json.loads(line)
            except ValueError:
                obj = None
            if isinstance(obj, dict):
                msg = next((str(obj[k]) for k in MESSAGE_KEYS if k in obj), None)
                if msg:
                    self.last_message = msg[:300]
                f = fraction_from_obj(obj)
                if f is not None:
                    self.explicit_seen = True
                    self.explicit = (f, now, msg or line[:200])
                return
        pcts = [float(m.group(1)) for m in PCT.finditer(line) if float(m.group(1)) <= 100]
        if pcts:
            self.heuristic = (pcts[-1] / 100, now, line[:200])
            return
        for m in reversed(list(FRAC.finditer(line))):
            done, total = int(m.group(1)), int(m.group(2))
            if total > 1 and done <= total:
                self.heuristic = (done / total, now, line[:200])
                return

    def snapshot(self) -> dict | None:
        best = self.explicit or self.heuristic
        if self.explicit and self.heuristic and self.heuristic[1] > self.explicit[1] + 30:
            best = self.heuristic  # explicit stream went quiet, heuristic is still moving
        if not best:
            return None
        frac, at, detail = best
        return {"fraction": round(frac, 4), "source": "explicit" if best is self.explicit else "heuristic",
                "detail": detail, "age": round(time.time() - at, 1)}


# --- layer 3: decision model -------------------------------------------------

PHASES = {
    "starting": "Initializing: loading, installing, connecting, compiling before the main work",
    "working": "Actively making progress on the main task",
    "finishing": "Wrapping up: writing results, cleaning up, printing a summary",
    "waiting_for_input": "Blocked on a prompt, confirmation, password, or other input",
    "stalled": "Still running but showing no evidence of progress; may be hung or looping",
    "failing": "Hitting errors it will not recover from, even if still running",
}
PROGRESS_LEVELS = ["0-20% done", "20-40% done", "40-60% done", "60-80% done", "80-100% done"]

QUESTIONS = [
    Question("phase", "choice", "Which phase is this running program in right now?", options=PHASES),
    Question("progress", "scale", "Roughly how far through its overall task is the program?",
             levels=PROGRESS_LEVELS),
    Question("needs_input", "yesno",
             "Is the program currently waiting for someone to type input or answer a prompt?"),
    Question("erroring", "yesno",
             "Has the program hit an error that will make the task fail?"),
]


def build_state(info: dict, tail: str, max_chars: int) -> str:
    header = "\n".join(f"{k}: {v}" for k, v in info.items() if v not in (None, "", {}))
    budget = max(1000, max_chars - len(header) - 100)
    tail = tail[-budget:]
    return f"PROCESS\n{header}\n\nRECENT OUTPUT (oldest first, most recent at the bottom)\n{tail}"


async def infer_with_model(decider: Decider, state: str) -> dict:
    started = time.time()
    try:
        ans = await decider.decide(state, QUESTIONS)
    except Exception as e:  # never let a model failure break status
        return {"backend": decider.name, "error": f"{type(e).__name__}: {e}", "at": started}
    ph, pr, ni, er = ans["phase"], ans["progress"], ans["needs_input"], ans["erroring"]
    out = {
        "backend": decider.name,
        "at": started,
        "latency_ms": round((time.time() - started) * 1000),
        "phase": ph.choice,
        "phase_confidence": ph.confidence,
        "phase_distribution": ph.distribution,
        "needs_input": ni.probability,
        "erroring": er.probability,
    }
    if pr.expectation is not None:
        out["progress_fraction"] = round(min(1.0, (pr.expectation + 0.5) / 5), 3)
        out["progress_confidence"] = pr.confidence
    errors = {a.id: a.error for a in ans.values() if a.error}
    if errors:
        out["errors"] = errors
    return out
