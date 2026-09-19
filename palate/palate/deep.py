"""Deep authoring — Claude Code turns the structured skeleton into a detailed doc.

`document.build_document` produces a sectioned skeleton entirely from graph structure,
and tags each section with the **files** a deep author should read (the exemplars the
graph already identified). `author_deep` hands each section to Claude Code, which runs
*inside the repo* so it can read those files and write real depth: an architecture
narrative, a concrete code example pulled from the actual source, and gotchas — grounded
in the graph's evidence, not hallucinated.

This is the live seam (spends Agent-SDK credits), so it is opt-in. With no `claude` CLI
or on failure it falls back to the deterministic section, so output is never worse.
With `jev`, sections are first scored on how much a code-grounded rewrite would help
(judgments.rank_sections) and only the top `max_sections` go to Claude Code."""
from __future__ import annotations

from typing import Optional

from .document import PlaybookDoc, Section, build_document
from .reflect import run_claude

_SYSTEM = ("You are a staff engineer writing the CLAUDE.md that an AI coding agent will "
           "rely on for this repository. Be concrete and specific to THIS codebase. Use "
           "real names and paths. No filler, no restating the obvious.")


def _enrich_section(section: Section, repo_dir: str, model: Optional[str]) -> Section:
    files = section.evidence.get("files", []) or []
    dirs = section.evidence.get("dirs", []) or []
    read_hint = ""
    if files:
        read_hint = ("Read these representative files first, then ground your answer in "
                     f"them (quote a short real snippet): {', '.join(files[:4])}.")
    elif dirs:
        read_hint = f"Skim these directories to ground your answer: {', '.join(dirs[:4])}."
    prompt = (
        f"Here is a draft '{section.title}' section for this repo's CLAUDE.md, derived "
        f"from static analysis:\n\n{section.body}\n\n{read_hint}\n\n"
        "Rewrite it as a tight, detailed section: keep the facts, add the *why* and a "
        "concrete example or rule an agent would actually need (with a real ≤8-line code "
        "snippet from the repo where useful). Output GitHub-flavoured markdown for the "
        "section body only (no heading).")
    out = run_claude(prompt, model=model, cwd=repo_dir, system=_SYSTEM,
                     allowed_tools="Read,Grep,Glob", timeout=180)
    return Section(section.title, out, section.evidence) if out else section


def author_deep(graph, repo_dir: str, name: str = "Repo",
                model: Optional[str] = None, sections: Optional[list] = None,
                jev=None, max_sections: int = 4, enrich=None) -> PlaybookDoc:
    """Build the structured skeleton, then have Claude Code deepen each section by
    reading the repo. `sections` optionally restricts which titles to enrich (the rest
    stay deterministic) to bound cost; with `jev` and no explicit list, Jev picks the
    `max_sections` sections that most need the code. `enrich` is injectable for tests."""
    doc = build_document(graph, name=name)
    enrich = enrich or _enrich_section
    if sections is None and jev is not None:
        from .judgments import DEEPEN_MIN_SCORE, rank_sections
        ranked = rank_sections(doc.sections, jev)
        sections = [s.title for s, sc in ranked[:max_sections] if sc >= DEEPEN_MIN_SCORE]
    enriched = []
    for s in doc.sections:
        if sections is None or s.title in sections:
            enriched.append(enrich(s, repo_dir, model))
        else:
            enriched.append(s)
    return PlaybookDoc(name=doc.name, intro=doc.intro, sections=enriched)
