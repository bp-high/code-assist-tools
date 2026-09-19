"""GEPA-style playbook optimizer.

GEPA (Genetic-Pareto) optimizes the *text components* of an AI system by reflecting on
eval feedback and keeping a Pareto frontier rather than a single best. Palate does the
same to the playbook: reflect on which conventions the failing tasks needed but the
playbook didn't cover -> targeted add/drop/rewrite mutations -> Pareto-select over
(coverage, tokens). The optimum is a *minimal high-coverage* playbook.

Two mutation sources:
  - deterministic operators (add the highest-value uncovered rule, drop deadweight) —
    offline, what `optimize()` uses by default.
  - a `reflector` (reflect.ClaudeReflector) — the GEPA reflection engine: Claude Code
    reads the current rules + weak spots and proposes textual edits. Optional, live,
    credit-spending; pass `reflector=` to enable.

Two evaluator seams:
  - CoverageEvaluator (here): deterministic, offline; scores by how well a playbook
    covers the conventions each task's graph-derived gold solution needs. Pass
    `judge=judgments.SemanticCoverage(jev)` and coverage for LLM/hand-written rules is
    judged from their *text* (a Jev Noul per convention, cached) instead of trusted
    from their tags — so a reflector edit with a wrong tag can't claim coverage.
  - AgentEvaluator (agent_eval.py): the live seam — runs `claude -p` with the playbook
    and verifies with tests. Same `evaluate(playbook)` shape."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol

from .conventions import mine_conventions
from .graph import tasks_from_snapshot
from .playbook import BASE_PREAMBLE, Playbook, Rule


@dataclass
class EvalResult:
    accuracy: float      # mean fraction of each task's needed conventions covered
    tokens: int
    score: float         # accuracy - lam * tokens/token_ref
    extra: dict = field(default_factory=dict)   # evaluator-specific detail (e.g. rule adherence)


class Evaluator(Protocol):
    def evaluate(self, playbook: Playbook) -> EvalResult: ...


class Reflector(Protocol):
    def reflect(self, playbook: Playbook, weak: list) -> list: ...   # -> list[Rule]


class CoverageEvaluator:
    """Deterministic offline objective. A task 'needs' a convention when that
    convention covers any node in the task's gold set; a playbook 'covers' it when a
    rule carries its tag. Accuracy is mean coverage across tasks; score subtracts a
    token penalty normalised to the seed (dump-everything) size, so `lam` reads as
    'how much accuracy you'd trade to drop the whole playbook'."""

    def __init__(self, graph, conventions, tasks=None, lam: float = 0.15,
                 token_ref: Optional[int] = None, judge=None):
        self.lam = lam
        self.conventions = list(conventions)
        self.judge = judge                       # judgments.SemanticCoverage or None
        tasks = tasks or tasks_from_snapshot(graph.snapshot())
        self.task_needs = []
        for t in tasks:
            need = frozenset(c.id for c in self.conventions if c.covers & t.gold)
            if need:
                self.task_needs.append(need)
        self.token_ref = token_ref or 1
        self._needed = frozenset().union(*self.task_needs) if self.task_needs else frozenset()

    def covered(self, pb: Playbook) -> set:
        """Mined rules cover what their tags say. Rules an LLM or a human wrote are
        judged from their text when a judge is available (tags are a claim, not proof)."""
        if self.judge is None:
            return pb.covered()
        cov: set = set()
        needed = [c for c in self.conventions if c.id in self._needed]
        for r in pb.rules:
            if r.source in ("llm", "hand"):
                cov |= self.judge(r, needed)
            else:
                cov |= set(r.tags)
        return cov

    def evaluate(self, pb: Playbook) -> EvalResult:
        cov = self.covered(pb)
        if self.task_needs:
            acc = sum(len(need & cov) / len(need) for need in self.task_needs) / len(self.task_needs)
        else:
            acc = 1.0
        score = acc - self.lam * pb.tokens / self.token_ref
        return EvalResult(round(acc, 4), pb.tokens, round(score, 4))

    def uncovered_conventions(self, pb: Playbook) -> set:
        """Convention ids some task needs but the playbook doesn't cover — the 'weak
        spots' a reflector is asked to address."""
        cov = self.covered(pb)
        weak: set = set()
        for need in self.task_needs:
            weak |= (need - cov)
        return weak


# --- Pareto + mutation -----------------------------------------------------

def pareto_front(scored: list) -> list:
    """Non-dominated (playbook, EvalResult) pairs over (accuracy↑, tokens↓)."""
    front = []
    for pb, r in scored:
        dominated = any(
            (o.accuracy >= r.accuracy and o.tokens <= r.tokens) and
            (o.accuracy > r.accuracy or o.tokens < r.tokens)
            for _, o in scored)
        if not dominated:
            front.append((pb, r))
    return front


def _deterministic_mutations(pb: Playbook, ev: CoverageEvaluator, all_rules: list) -> list:
    """Reflective add (the uncovered rule that most improves score) and drop (the
    rule whose removal most improves score). Deterministic tie-breaks."""
    children = []
    present = {r.id for r in pb.rules}

    best_add, best_add_s = None, ev.evaluate(pb).score
    for r in sorted((r for r in all_rules if r.id not in present), key=lambda r: r.id):
        s = ev.evaluate(pb.add(r)).score
        if s > best_add_s:
            best_add_s, best_add = s, pb.add(r)
    if best_add is not None:
        children.append(best_add)

    best_drop, best_drop_s = None, ev.evaluate(pb).score
    for r in sorted(pb.rules, key=lambda r: r.id):
        s = ev.evaluate(pb.drop(r.id)).score
        if s > best_drop_s:
            best_drop_s, best_drop = s, pb.drop(r.id)
    if best_drop is not None:
        children.append(best_drop)
    return children


def _reflective_mutations(pb: Playbook, ev: CoverageEvaluator, reflector: Reflector) -> list:
    """Ask the reflector (Claude Code, live) for textual edits addressing the weak
    spots, then apply each as a rewrite/add. Candidates are scored + Pareto-selected
    like any other, so a bad LLM edit simply loses."""
    weak = sorted(ev.uncovered_conventions(pb))
    proposed = reflector.reflect(pb, weak) or []
    return [pb.replace(r) for r in proposed]


@dataclass
class OptimizeReport:
    tasks: int
    conventions: int
    generic: EvalResult           # base preamble only
    dump_all: EvalResult          # every mined convention
    optimized: EvalResult
    frontier: list = field(default_factory=list)   # [(accuracy, tokens)]
    reflected: int = 0            # how many reflector-authored candidates were tried


def optimize(graph, name: str = "Repo", rounds: int = 6, lam: float = 0.15,
             tasks=None, reflector: Optional[Reflector] = None, jev=None) -> tuple:
    """Evolve a playbook toward maximal convention coverage per token. Pass a
    `reflector` to enable Claude Code's GEPA reflection (live). Pass `jev` to (a) prune
    noise conventions before seeding and (b) judge LLM-authored rules' coverage from
    their text. Returns the optimized Playbook and an OptimizeReport."""
    convs = mine_conventions(graph)
    judge = None
    if jev is not None:
        from .judgments import NOISE_THRESHOLD, SemanticCoverage, judge_noise
        noise = judge_noise(convs, jev)
        convs = [c for c in convs if noise.get(c.id, 0.0) < NOISE_THRESHOLD]
        judge = SemanticCoverage(jev)
    all_rules = [c.to_rule() for c in convs]
    seed = Playbook(name, BASE_PREAMBLE, all_rules)
    generic = Playbook(name, BASE_PREAMBLE, [])
    ev = CoverageEvaluator(graph, convs, tasks=tasks, lam=lam, token_ref=max(seed.tokens, 1),
                           judge=judge)

    def key(pb: Playbook):
        return frozenset((r.id, r.text) for r in pb.rules)

    pop = {key(generic): (generic, ev.evaluate(generic)),
           key(seed): (seed, ev.evaluate(seed))}
    reflected = 0

    for _ in range(rounds):
        front = pareto_front(list(pop.values()))
        children: list = []
        for pb, _ in front:
            children += _deterministic_mutations(pb, ev, all_rules)
        if reflector is not None:
            best_pb = max(front, key=lambda pr: pr[1].score)[0]
            refl = _reflective_mutations(best_pb, ev, reflector)
            reflected += len(refl)
            children += refl
        for child in children:
            k = key(child)
            if k not in pop:
                pop[k] = (child, ev.evaluate(child))

    best_pb, best_res = max(pop.values(), key=lambda pr: (pr[1].score, -pr[1].tokens))
    front = sorted(((r.accuracy, r.tokens) for _, r in pareto_front(list(pop.values()))),
                   key=lambda x: -x[0])
    report = OptimizeReport(
        tasks=len(ev.task_needs), conventions=len(convs),
        generic=pop[key(generic)][1], dump_all=pop[key(seed)][1],
        optimized=best_res, frontier=front, reflected=reflected)
    return best_pb, report
