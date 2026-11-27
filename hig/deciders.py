"""Pluggable decision-model backends.

Two wire contracts cover the current decision models:

  * TypeSafe "System One"  POST /v1/systemone   -> Jev (hosted), Kev, Strands Decider,
    Open-Jev, or anything else that speaks the same contract.
  * Levanto Sage           POST /decide(/batch) -> via the official `levanto` SDK.

Everything above this module only uses three question kinds:
  yesno  -> probability of "yes"
  choice -> chosen option + distribution
  scale  -> expected level 0..4 (always 5 levels, because Sage requires exactly 5)
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Protocol

import httpx


@dataclass
class Question:
    id: str
    kind: str                                    # "yesno" | "choice" | "scale"
    instructions: str
    options: dict[str, str | None] | None = None  # choice: name -> description
    levels: list[str] | None = None               # scale: exactly 5, low -> high


@dataclass
class Answer:
    id: str
    kind: str
    probability: float | None = None              # yesno
    choice: str | None = None                     # choice
    distribution: dict[str, float] = field(default_factory=dict)
    expectation: float | None = None              # scale, 0..4
    confidence: float | None = None
    error: str | None = None


class Decider(Protocol):
    name: str
    max_state_chars: int

    async def decide(self, state: str, questions: list[Question]) -> dict[str, Answer]: ...


class SystemOneDecider:
    """Any server implementing TypeSafe's System One contract."""

    def __init__(self, name: str, base_url: str, model: str, api_key: str | None = None,
                 timeout: float = 30.0, max_state_chars: int = 24_000, transport=None):
        self.name = name
        self.model = model
        self.max_state_chars = max_state_chars
        # Kev's server ignores the key unless KEV_API_KEY is set; TypeSafe clients always send one.
        headers = {"Authorization": f"Bearer {api_key or 'local'}"}
        self._http = httpx.AsyncClient(base_url=base_url.rstrip("/"), headers=headers,
                                       timeout=timeout, transport=transport)

    async def decide(self, state: str, questions: list[Question]) -> dict[str, Answer]:
        wire = {}
        for q in questions:
            if q.kind == "yesno":
                wire[q.id] = {"type": "noul", "instructions": q.instructions}
            elif q.kind == "choice":
                wire[q.id] = {"type": "choice", "instructions": q.instructions, "criteria": q.options}
            elif q.kind == "scale":
                wire[q.id] = {"type": "score", "instructions": q.instructions, "criteria": q.levels}
        r = await self._http.post("/v1/systemone",
                                  json={"state": state, "model": self.model, "questions": wire})
        r.raise_for_status()
        raw = r.json().get("answers", {})

        out: dict[str, Answer] = {}
        for q in questions:
            a = raw.get(q.id)
            if a is None:
                out[q.id] = Answer(q.id, q.kind, error="missing from response")
            elif q.kind == "yesno":
                p = a.get("noul")
                out[q.id] = Answer(q.id, q.kind, probability=p,
                                   confidence=None if p is None else abs(2 * p - 1))
            elif q.kind == "choice":
                out[q.id] = Answer(q.id, q.kind, choice=a.get("choice"),
                                   distribution=a.get("probabilities", {}),
                                   confidence=a.get("confidence"))
            else:
                out[q.id] = Answer(q.id, q.kind, expectation=a.get("score"),
                                   confidence=a.get("confidence"))
        return out


class SageDecider:
    """Levanto Sage through the official SDK (pip install levanto)."""

    def __init__(self, name: str, api_key: str, base_url: str = "https://sage.levanto.ai",
                 timeout: float = 30.0, max_state_chars: int = 60_000):
        from levanto import AsyncLevantoClient  # imported lazily so it stays optional
        self.name = name
        self.max_state_chars = max_state_chars  # Sage caps the full request at ~32k tokens
        self._client = AsyncLevantoClient(api_key=api_key, base_url=base_url, timeout=timeout)

    async def decide(self, state: str, questions: list[Question]) -> dict[str, Answer]:
        from levanto import Choice, ChoiceOption, Scale, YesNo

        qs = []
        for q in questions:
            if q.kind == "yesno":
                qs.append(YesNo(q.instructions, id=q.id))
            elif q.kind == "choice":
                opts = [ChoiceOption(option=k, description=v) for k, v in (q.options or {}).items()]
                qs.append(Choice(q.instructions, opts, id=q.id))
            else:
                qs.append(Scale(q.instructions, q.levels, id=q.id))

        items = await self._client.decide(state, qs)  # list -> one /decide/batch call
        out: dict[str, Answer] = {}
        for q, item in zip(questions, items):
            if not item.get("ok"):
                out[q.id] = Answer(q.id, q.kind, error=item.get("error", "unknown error"))
                continue
            r = item["result"]
            if q.kind == "yesno":
                out[q.id] = Answer(q.id, q.kind, probability=r["probability"],
                                   confidence=r["confidence"])
            elif q.kind == "choice":
                out[q.id] = Answer(q.id, q.kind, choice=r["chosen"], confidence=r["confidence"],
                                   distribution={p["option"]: p["probability"]
                                                 for p in r["probabilities"]})
            else:
                out[q.id] = Answer(q.id, q.kind, expectation=r["expectation"],
                                   confidence=r["confidence"])
        return out


SYSTEM_ONE_BACKENDS = {"kev", "jev", "strands", "systemone"}
DEFAULT_KEY_ENV = {"jev": "TYPESAFE_API_KEY", "sage": "LEVANTO_API_KEY"}


def build_decider(cfg: dict) -> Decider | None:
    """cfg is the [decider] table from config.toml."""
    backend = cfg.get("backend", "none")
    if backend == "none":
        return None
    sub = cfg.get(backend, {})
    key_env = sub.get("api_key_env") or DEFAULT_KEY_ENV.get(backend)
    api_key = os.environ.get(key_env) if key_env else sub.get("api_key")

    if backend in SYSTEM_ONE_BACKENDS:
        for required in ("base_url", "model"):
            if not sub.get(required):
                raise ValueError(f"[decider.{backend}] needs '{required}'")
        return SystemOneDecider(backend, sub["base_url"], sub["model"], api_key,
                                timeout=sub.get("timeout", 30.0),
                                max_state_chars=sub.get("max_state_chars", 24_000))
    if backend == "sage":
        if not api_key:
            raise ValueError("[decider.sage] needs an API key (api_key_env, default LEVANTO_API_KEY)")
        return SageDecider("sage", api_key, sub.get("base_url", "https://sage.levanto.ai"),
                           timeout=sub.get("timeout", 30.0),
                           max_state_chars=sub.get("max_state_chars", 60_000))
    raise ValueError(f"unknown decider backend: {backend}")
