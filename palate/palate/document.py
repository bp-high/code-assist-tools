"""Deeper, structured playbook documents.

The flat convention list is a quick skeleton. `build_document` turns the same graph
evidence into a *sectioned* CLAUDE.md with real depth that's still 100% derived from
structure (no LLM):

  - Project map      : area -> path -> what's there (with example symbols)
  - Extension points : each key interface, its real implementers + file locations, and
                       a concrete exemplar to mirror
  - Naming / Testing / Data conventions
  - Component notes  : the notable symbols per top directory

The genuinely *detailed* prose (architecture narrative, code examples, gotchas) needs
to read the code — that's `deep.author_deep`, which hands these sections to Claude Code
to enrich. So this module is the deterministic skeleton; deep.py is the live depth."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .conventions import _is_noise, looks_like_method, mine_conventions
from .tokens import est_tokens


@dataclass
class Section:
    title: str
    body: str
    evidence: dict = field(default_factory=dict)   # files/symbols a deep author should read

    def render(self, level: int = 2) -> str:
        return f"{'#' * level} {self.title}\n\n{self.body.rstrip()}\n"


@dataclass
class PlaybookDoc:
    name: str
    intro: str
    sections: list = field(default_factory=list)

    @property
    def tokens(self) -> int:
        return est_tokens(self.intro) + sum(est_tokens(s.body) for s in self.sections)

    def render(self) -> str:
        out = [f"# {self.name} — house style & architecture", "", self.intro.strip(), ""]
        for s in self.sections:
            out.append(s.render())
        return "\n".join(out).rstrip() + "\n"


def _dirname(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in (path or "") else "."


def build_document(graph, name: str = "Repo", max_components: int = 8,
                   max_interfaces: int = 10) -> PlaybookDoc:
    snap = graph.snapshot()
    nodes = {n["id"]: n for n in snap["nodes"]}
    edges = snap["edges"]
    generated = {nid for nid, n in nodes.items() if _is_noise(n)}

    def path_of(nid: str) -> str:
        return (nodes.get(nid, {}).get("attrs", {}) or {}).get("path", "") or ""

    # symbols per directory (authored only)
    defines = defaultdict(list)
    for e in edges:
        if e["kind"] == "DEFINES" and e["dst"] not in generated:
            defines[_dirname(path_of(e["dst"]) or nodes.get(e["src"], {}).get("name", ""))].append(e["dst"])
    dir_syms = {d: s for d, s in defines.items() if d not in (".", "") and s}
    top_dirs = sorted(dir_syms.items(), key=lambda kv: -len(kv[1]))

    # implementers per interface (authored only, real interfaces not methods)
    impls = defaultdict(list)
    for e in edges:
        if e["kind"] == "IMPLEMENTS" and e["src"] not in generated:
            impls[e["dst"]].append(e["src"])
    real_ifaces = []   # [(iface_id, [member_ids])], strongest first
    for iface, members in sorted(impls.items(), key=lambda kv: -len(kv[1])):
        iname = nodes.get(iface, {}).get("name", "")
        names = [nodes[m]["name"] for m in members if m in nodes]
        if iname and len(members) >= 2 and not looks_like_method(iname, names):
            real_ifaces.append((iface, members))

    convs = mine_conventions(graph, min_support=2)
    sections: list = []

    # --- intro -------------------------------------------------------------
    ifc_names = [nodes[i]["name"] for i, _ in real_ifaces][:6]
    intro = (f"`{name}` spans {len([n for n in nodes.values() if n['kind']=='Symbol'])} symbols "
             f"across {len(dir_syms)} source areas. "
             + (f"Its core extension points are the "
                f"{', '.join(f'`{x}`' for x in ifc_names)} interfaces. " if ifc_names else "")
             + "Follow the conventions below; prefer existing patterns and mirror the "
               "closest example when adding code.")

    # --- project map -------------------------------------------------------
    rows = ["| Area | Path | Example symbols |", "| --- | --- | --- |"]
    for d, syms in top_dirs[:max_components]:
        ex = ", ".join(sorted({nodes[s]["name"] for s in syms})[:4])
        rows.append(f"| {d.rstrip('/').rsplit('/',1)[-1]} | `{d}/` | {ex} |")
    sections.append(Section("Project map", "\n".join(rows),
                            evidence={"dirs": [d for d, _ in top_dirs[:max_components]]}))

    # --- extension points (interfaces) ------------------------------------
    ext = []
    ev_files = []
    for iface, members in real_ifaces[:max_interfaces]:
        members = [m for m in members if m not in generated]
        iname = nodes.get(iface, {}).get("name", "")
        locs = sorted({(nodes[m]["name"], path_of(m)) for m in members if m in nodes})
        exemplar = next((p for _, p in locs if p), "")
        impl_list = ", ".join(f"`{nm}`" + (f" ({p})" if p else "") for nm, p in locs[:4])
        ext.append(f"- **`{iname}`** — implemented by {impl_list}"
                   + (f", +{len(locs)-4} more" if len(locs) > 4 else "") + ". "
                   + (f"To add one, implement `{iname}` mirroring `{exemplar}`." if exemplar
                      else f"To add one, implement `{iname}` mirroring the closest existing type."))
        if exemplar:
            ev_files.append(exemplar)
    if ext:
        sections.append(Section("Extension points (implement these to extend)",
                                "\n".join(ext), evidence={"files": ev_files}))

    # --- conventions by kind ----------------------------------------------
    naming = [c for c in convs if c.kind == "naming"]
    if naming:
        sections.append(Section("Naming", "\n".join(f"- {c.statement}" for c in naming)))
    testing = [c for c in convs if c.kind == "testing"]
    data = [c for c in convs if c.kind == "data"]
    if testing or data:
        body = "\n".join(f"- {c.statement}" for c in testing + data)
        sections.append(Section("Testing & data", body))

    # --- component notes ---------------------------------------------------
    notes = []
    for d, syms in top_dirs[:max_components]:
        names = sorted({nodes[s]["name"] for s in syms})
        notes.append(f"- **`{d}/`** ({len(syms)} symbols): {', '.join(names[:8])}"
                     + (" …" if len(names) > 8 else ""))
    sections.append(Section("Component notes", "\n".join(notes),
                            evidence={"dirs": [d for d, _ in top_dirs[:max_components]]}))

    return PlaybookDoc(name=name, intro=intro, sections=sections)
