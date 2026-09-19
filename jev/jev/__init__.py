"""jev — the System One seam shared by the four code-assist tools.

Jev (TypeSafe AI) is a *System One* model: it evaluates a `state` against typed
questions and returns calibrated decisions — a probability (Noul), a pick with a
distribution (Choice), a position on ordered levels (Score) — in one forward pass,
never free text. That makes it the right primitive for the decision points inside a
coding-agent toolchain that today are regexes, heuristics, or a full Claude call:
routing, reranking, gating, filtering, scoring.

    from jev import Jev, noul, choice, score
    jev = Jev.from_env()                 # None until TYPESAFE_API_KEY is set
    if jev:
        a = jev.ask({"query": "who calls FlushDB"},
                    {"structural": noul("Can `query` be answered from a call graph?")})
        a.noul("structural")             # -> 0.97

Every seam in the tools takes `jev=None` and keeps its deterministic path when the
client is absent, so tests and offline runs stay green and free."""
from .client import (API_KEY_ENV, BASE_URL_ENV, DEFAULT_BASE_URL, DEFAULT_MODEL,
                     MODEL_ENV, USD_PER_MTOK_INPUT, Answer, Answers, FakeJev, Jev,
                     JevError, Usage, batched)
from .questions import choice, noul, score

__all__ = ["Jev", "FakeJev", "JevError", "Answer", "Answers", "Usage", "batched",
           "noul", "choice", "score", "API_KEY_ENV", "BASE_URL_ENV", "MODEL_ENV",
           "DEFAULT_BASE_URL", "DEFAULT_MODEL", "USD_PER_MTOK_INPUT"]
