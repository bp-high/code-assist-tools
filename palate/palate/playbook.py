"""The optimizable artifact: a Playbook (what becomes the agent's CLAUDE.md).

A Playbook is a base preamble plus a set of named Rules. Each Rule encodes one or
more mined conventions (its `tags`), so the optimizer can reason about *which*
conventions a playbook covers and trade coverage against token cost. Keeping rules
addressable (by id/tag) is what makes GEPA-style targeted mutation possible — you
edit components, not a monolithic prompt blob."""
from __future__ import annotations

from dataclasses import dataclass, field

from .tokens import est_tokens


@dataclass(frozen=True)
class Rule:
    id: str
    text: str                       # the instruction the agent reads
    tags: tuple = ()                # convention ids this rule encodes
    source: str = "mined"           # mined | base | llm | hand

    @property
    def tokens(self) -> int:
        return est_tokens(self.text)


@dataclass
class Playbook:
    name: str
    base: str = ""                  # generic preamble (always present)
    rules: list = field(default_factory=list)   # list[Rule]

    @property
    def tokens(self) -> int:
        return est_tokens(self.base) + sum(r.tokens for r in self.rules)

    def covered(self) -> set:
        """Convention ids this playbook encodes (across all its rules)."""
        return {t for r in self.rules for t in r.tags}

    def with_rules(self, rules: list) -> "Playbook":
        return Playbook(self.name, self.base, list(rules))

    def add(self, rule: Rule) -> "Playbook":
        if any(r.id == rule.id for r in self.rules):
            return self
        return self.with_rules(self.rules + [rule])

    def drop(self, rule_id: str) -> "Playbook":
        return self.with_rules([r for r in self.rules if r.id != rule_id])

    def replace(self, rule: Rule) -> "Playbook":
        """Rewrite a rule in place (same id, new text) — what the LLM reflector does."""
        return self.with_rules([rule if r.id == rule.id else r for r in self.rules]) \
            if any(r.id == rule.id for r in self.rules) else self.add(rule)

    def render(self) -> str:
        """Emit the CLAUDE.md the agent reads."""
        out = [f"# {self.name} — house style", ""]
        if self.base:
            out += [self.base.strip(), ""]
        if self.rules:
            out += ["## Conventions (learned from this codebase)", ""]
            for r in self.rules:
                out.append(f"- {r.text}")
        return "\n".join(out) + "\n"


BASE_PREAMBLE = (
    "Follow this repository's established conventions over generic defaults. "
    "Prefer existing patterns and helpers; match the surrounding code."
)
