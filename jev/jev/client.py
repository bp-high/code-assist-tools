"""Stdlib HTTP client for TypeSafe's System One endpoint (Jev).

    POST {base_url}/v1/systemone
    Authorization: Bearer $TYPESAFE_API_KEY
    {"state": ..., "model": "jev-latest", "questions": {id: Question}}
    -> {"model": ..., "answers": {id: Answer}, "usage": {input_tokens, output_tokens}}

Design notes (from the TypeSafe skill + docs):
  - Ask every independent question about one state in ONE request (fan-out); they run
    in parallel and extra questions are nearly free. `batched` helps split a long
    candidate list across requests so the state stays small (Jev suffers context rot).
  - 429/529 are retried with exponential backoff. Anything else raises JevError so a
    caller's `try/except` (or `Jev.from_env()` returning None) keeps the deterministic
    path in charge.
  - A `Usage` ledger accumulates tokens + estimated cost so eval harnesses can report
    what the Jev layer cost next to the agent's own cost.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional

# Environment variable names match TypeSafe's SDK constants, so one export works for
# both this client and `typesafe-sdk` if you also install it.
API_KEY_ENV = "TYPESAFE_API_KEY"
BASE_URL_ENV = "TYPESAFE_BASE_URL"
MODEL_ENV = "TYPESAFE_DEFAULT_MODEL"
DEFAULT_BASE_URL = "https://api.typesafe.ai"
DEFAULT_MODEL = "jev-latest"
USD_PER_MTOK_INPUT = 0.042          # jev-1.13 list price; output tokens are free
_RETRY_STATUSES = {429, 529}


class JevError(RuntimeError):
    """The API refused or failed the request (auth, validation, overload after retries)."""


# --- answers ----------------------------------------------------------------

@dataclass
class Answer:
    type: str
    noul: Optional[float] = None
    choice: Optional[str] = None
    score: Optional[float] = None
    probabilities: dict = field(default_factory=dict)
    confidence: Optional[float] = None
    legend: dict = field(default_factory=dict)

    @classmethod
    def from_json(cls, d: dict) -> "Answer":
        return cls(type=d.get("type", ""), noul=d.get("noul"), choice=d.get("choice"),
                   score=d.get("score"), probabilities=dict(d.get("probabilities") or {}),
                   confidence=d.get("confidence"), legend=dict(d.get("legend") or {}))

    @property
    def p(self) -> float:
        """The headline probability: P(yes) for a Noul, P(chosen) for a Choice, and
        the top level's probability for a Score."""
        if self.type == "noul":
            return float(self.noul or 0.0)
        if self.probabilities:
            return float(max(self.probabilities.values()))
        return 0.0


@dataclass
class Usage:
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, usage: Optional[dict]) -> None:
        self.requests += 1
        if usage:
            self.input_tokens += int(usage.get("input_tokens") or 0)
            self.output_tokens += int(usage.get("output_tokens") or 0)

    @property
    def cost_usd(self) -> float:
        return round(self.input_tokens / 1_000_000 * USD_PER_MTOK_INPUT, 6)

    def as_dict(self) -> dict:
        return {"requests": self.requests, "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens, "cost_usd": self.cost_usd}


class Answers(Mapping):
    """One typed answer per question id, plus the model that answered and usage."""

    def __init__(self, answers: dict, model: str = "", usage: Optional[dict] = None):
        self._a = {k: (v if isinstance(v, Answer) else Answer.from_json(v)) for k, v in answers.items()}
        self.model = model
        self.usage = dict(usage or {})

    def __getitem__(self, k: str) -> Answer: return self._a[k]
    def __iter__(self) -> Iterator[str]: return iter(self._a)
    def __len__(self) -> int: return len(self._a)

    def noul(self, k: str, default: float = 0.0) -> float:
        a = self._a.get(k)
        return float(a.noul) if a and a.noul is not None else default

    def choice(self, k: str, default: Optional[str] = None) -> Optional[str]:
        a = self._a.get(k)
        return a.choice if a and a.choice is not None else default

    def score(self, k: str, default: float = 0.0) -> float:
        a = self._a.get(k)
        return float(a.score) if a and a.score is not None else default

    def confidence(self, k: str, default: float = 0.0) -> float:
        a = self._a.get(k)
        return float(a.confidence) if a and a.confidence is not None else default

    def probabilities(self, k: str) -> dict:
        a = self._a.get(k)
        return dict(a.probabilities) if a else {}


# --- client -----------------------------------------------------------------

Transport = Callable[[str, dict, bytes, float], tuple]   # (url, headers, body, timeout) -> (status, body)


def _urllib_transport(url: str, headers: dict, body: bytes, timeout: float) -> tuple:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class Jev:
    """Sync client. Construct directly with `api_key=`, or `Jev.from_env()` which
    returns None when no key is configured — the tools treat None as "keep the
    deterministic path"."""

    def __init__(self, api_key: Optional[str] = None, base_url: Optional[str] = None,
                 model: Optional[str] = None, timeout: float = 30.0, retries: int = 3,
                 transport: Optional[Transport] = None):
        self.api_key = api_key or os.environ.get(API_KEY_ENV, "")
        if not self.api_key:
            raise JevError(f"no API key: set {API_KEY_ENV} or pass api_key=")
        self.base_url = (base_url or os.environ.get(BASE_URL_ENV) or DEFAULT_BASE_URL).rstrip("/")
        self.model = model or os.environ.get(MODEL_ENV) or DEFAULT_MODEL
        self.timeout, self.retries = timeout, retries
        self._transport = transport or _urllib_transport
        self.usage = Usage()

    @classmethod
    def from_env(cls, **kw) -> Optional["Jev"]:
        if not os.environ.get(API_KEY_ENV):
            return None
        return cls(**kw)

    @staticmethod
    def available() -> bool:
        return bool(os.environ.get(API_KEY_ENV))

    # -- the one call ------------------------------------------------------

    def ask(self, state: Any, questions: dict, model: Optional[str] = None) -> Answers:
        """Evaluate `state` against `questions` (a {id: question-dict} map). All
        questions see the same state and are answered in parallel."""
        if not questions:
            return Answers({}, model=model or self.model)
        payload = json.dumps({"state": state, "model": model or self.model,
                              "questions": questions}).encode()
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json", "User-Agent": "code-assist-tools/jev"}
        url = f"{self.base_url}/v1/systemone"
        delay = 0.5
        for attempt in range(self.retries + 1):
            try:
                status, body = self._transport(url, headers, payload, self.timeout)
            except (urllib.error.URLError, OSError, TimeoutError) as e:
                if attempt >= self.retries:
                    raise JevError(f"connection failed: {e}") from e
                time.sleep(delay); delay *= 2
                continue
            if status in _RETRY_STATUSES and attempt < self.retries:
                time.sleep(delay); delay *= 2
                continue
            if status != 200:
                raise JevError(f"HTTP {status}: {body[:300].decode('utf-8', 'ignore')}")
            data = json.loads(body)
            self.usage.add(data.get("usage"))
            return Answers(data.get("answers") or {}, model=data.get("model", ""),
                           usage=data.get("usage"))
        raise JevError("retries exhausted")

    def models(self) -> list:
        req = urllib.request.Request(f"{self.base_url}/v1/models",
                                     headers={"Authorization": f"Bearer {self.api_key}"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return (json.loads(resp.read()) or {}).get("models", [])


def batched(items: Iterable, n: int) -> Iterator[list]:
    """Yield lists of at most `n` items — split a long candidate list across requests
    so each state stays small (accuracy drops as irrelevant state grows)."""
    buf: list = []
    for it in items:
        buf.append(it)
        if len(buf) >= n:
            yield buf; buf = []
    if buf:
        yield buf


# --- test double --------------------------------------------------------------

class FakeJev:
    """Deterministic stand-in with the same `ask` surface, for tests and dry runs.

    Answers come from, in order: `fn(state, questions) -> {id: value}` if given;
    `nouls`/`choices`/`scores` dicts keyed by question id (a key may also be a prefix
    ending in '*'); else defaults (noul 0.5, first choice option, score 0). A Noul
    value is a float; a Choice value is an option name (probabilities peak on it); a
    Score value is a float position. Every call is recorded in `calls`."""

    def __init__(self, fn: Optional[Callable] = None, nouls: Optional[dict] = None,
                 choices: Optional[dict] = None, scores: Optional[dict] = None,
                 default_noul: float = 0.5, confidence: float = 0.9):
        self.fn, self.nouls, self.choices, self.scores = fn, dict(nouls or {}), dict(choices or {}), dict(scores or {})
        self.default_noul, self.confidence = default_noul, confidence
        self.model = "fake-jev"
        self.usage = Usage()
        self.calls: list = []

    @staticmethod
    def _lookup(table: dict, qid: str):
        if qid in table:
            return table[qid]
        for k, v in table.items():
            if k.endswith("*") and qid.startswith(k[:-1]):
                return v
        return None

    def ask(self, state: Any, questions: dict, model: Optional[str] = None) -> Answers:
        self.calls.append({"state": state, "questions": dict(questions)})
        scripted = self.fn(state, questions) if self.fn else {}
        out = {}
        for qid, q in questions.items():
            t = q["type"]
            val = scripted.get(qid) if scripted else None
            if t == "noul":
                p = val if val is not None else self._lookup(self.nouls, qid)
                out[qid] = {"type": "noul", "noul": self.default_noul if p is None else float(p)}
            elif t == "choice":
                opts = list(q["criteria"])
                pick = val if val is not None else self._lookup(self.choices, qid)
                pick = pick if pick in opts else opts[0]
                rest = (1 - self.confidence) / max(len(opts) - 1, 1)
                probs = {o: (self.confidence if o == pick else rest) for o in opts}
                out[qid] = {"type": "choice", "choice": pick, "probabilities": probs,
                            "confidence": self.confidence if len(opts) > 1 else 1.0}
            else:
                levels = list(q["criteria"])
                s = val if val is not None else self._lookup(self.scores, qid)
                s = 0.0 if s is None else float(s)
                probs = {str(i): 0.0 for i in range(len(levels))}
                probs[str(min(len(levels) - 1, max(0, round(s))))] = 1.0
                out[qid] = {"type": "score", "score": s, "probabilities": probs,
                            "legend": {str(i): l for i, l in enumerate(levels)},
                            "confidence": self.confidence}
        usage = {"input_tokens": len(json.dumps(state)) // 4 + 8 * len(questions), "output_tokens": len(questions)}
        self.usage.add(usage)
        return Answers(out, model=self.model, usage=usage)
