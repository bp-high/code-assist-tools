#!/usr/bin/env python3
"""Build agent playbooks for OSS repos with Cartograph + Palate.

    python demo.py            # CLAUDE.md + doc.md + playbook.md for each repo (free)
    python demo.py --deep     # also author deep.md via Claude Code (spends credits)
    python demo.py --jev      # Jev prunes noise / triages tasks / confirms scan hits (needs TYPESAFE_API_KEY)
    python demo.py --only grill moo-gbt

For each repo the pipeline is:

    repo  ──scip-{go,typescript,python}──▶  index.scip
          ──cartograph index──────────────▶  <repo>.real.json   (the code graph)
          ──palate {mine, author, optimize}─▶  playbooks/<repo>/ (the agent playbooks)
          ──palate author --deep (optional)─▶  playbooks/<repo>/deep.md

It uses an already-built graph at cartograph-mcp/<repo>.real.json when present
(fast, no toolchain needed); otherwise it clones + indexes from scratch, which needs
the matching SCIP indexer on PATH (scip-go / scip-typescript / scip-python). Missing
toolchain just skips that repo's build with a clear note — the rest still run."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
CARTO = os.path.join(ROOT, "cartograph-mcp")
PALATE = os.path.join(ROOT, "palate")
ALMANAC = os.path.join(ROOT, "almanac")
CRUCIBLE = os.path.join(ROOT, "crucible")
PLAYBOOKS = os.path.join(ROOT, "playbooks")
WORK = os.path.join(ROOT, ".work")            # scratch checkouts + indexes
JEV = os.path.join(ROOT, "jev")
for p in (PALATE, CARTO, ALMANAC, CRUCIBLE, JEV):
    sys.path.insert(0, p)

JEV_CLIENT = None                              # set by --jev when TYPESAFE_API_KEY is present

REPOS = [
    dict(name="grill", url="https://github.com/Swiggy/grill", lang="Go",
         indexer=["scip-go", "--output", "index.scip"], install=None),
    dict(name="ddb-protector", url="https://github.com/Swiggy/ddb-ondemand-protector",
         lang="Go", indexer=["scip-go", "--output", "index.scip"], install=None),
    dict(name="swipeable-tabs", url="https://github.com/Swiggy/swipeable-tabs",
         lang="TypeScript", indexer=["scip-typescript", "index", "--output", "index.scip"],
         install=["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund"]),
    dict(name="moo-gbt", url="https://github.com/Swiggy/Moo-GBT", lang="Python",
         indexer=["scip-python", "index", "--project-name", "moo-gbt", "--output", "index.scip"],
         install=None),
]


def rule(t: str) -> None:
    print(f"\n{'=' * 66}\n{t}\n{'=' * 66}", flush=True)


def log(msg: str) -> None:
    print(f"  {msg}", flush=True)


def have(cmd: str) -> bool:
    return shutil.which(cmd) is not None


def graph_for(name: str) -> str:
    return os.path.join(CARTO, f"{name}.real.json")


def checkout_for(name: str) -> str | None:
    c = os.path.join(WORK, name)
    return c if os.path.isdir(c) else None


def ensure_checkout(repo: dict) -> str | None:
    """A local checkout under .work/<name> (needed so --deep can read the code).
    Clones it if the graph fast-path meant we never cloned."""
    c = checkout_for(repo["name"])
    if c:
        return c
    if not have("git"):
        return None
    os.makedirs(WORK, exist_ok=True)
    dest = os.path.join(WORK, repo["name"])
    log(f"cloning {repo['url']} (for --deep)")
    if subprocess.run(["git", "clone", "--depth", "1", repo["url"], dest],
                      capture_output=True).returncode:
        return None
    return dest


def build_graph(repo: dict) -> str | None:
    """Path to a graph snapshot for the repo, building it from scratch if needed."""
    gp = graph_for(repo["name"])
    if os.path.exists(gp):
        log(f"using existing graph cartograph-mcp/{repo['name']}.real.json")
        return gp
    indexer = repo["indexer"][0]
    if not (have(indexer) and have("git")):
        log(f"SKIP build: `{indexer}` not on PATH — install it to index {repo['name']} from scratch")
        return None
    os.makedirs(WORK, exist_ok=True)
    checkout = os.path.join(WORK, repo["name"])
    if not os.path.isdir(checkout):
        log(f"cloning {repo['url']}")
        if subprocess.run(["git", "clone", "--depth", "1", repo["url"], checkout]).returncode:
            return None
    if repo["install"] and have(repo["install"][0]):
        log(f"installing deps ({repo['install'][0]})")
        subprocess.run(repo["install"], cwd=checkout, capture_output=True)
    log(f"indexing with {indexer}")
    if subprocess.run(repo["indexer"], cwd=checkout, capture_output=True).returncode:
        log("indexer failed"); return None
    log("cartograph index -> graph")
    r = subprocess.run([sys.executable, "-m", "cartograph.cli", "index", "--scip",
                        os.path.join(checkout, "index.scip"), "--repo", repo["name"], "--out", gp],
                       cwd=CARTO, env=dict(os.environ, PYTHONPATH=CARTO),
                       capture_output=True, text=True)
    if r.returncode:
        log(f"cartograph index failed: {r.stderr[-160:]}"); return None
    return gp


def build_playbooks(repo: dict, gp: str, deep: bool) -> tuple:
    global JEV_CLIENT
    from palate.conventions import build_seed_playbook
    from palate.document import build_document
    from palate.graph import CodeGraph
    from palate.optimize import optimize

    name = repo["name"]
    g = CodeGraph.load(gp)
    out = os.path.join(PLAYBOOKS, name)
    os.makedirs(out, exist_ok=True)

    def write(fn: str, text: str) -> None:
        with open(os.path.join(out, fn), "w") as fh:
            fh.write(text)

    write("CLAUDE.md", build_seed_playbook(g, name=name).render())       # palate mine
    write("doc.md", build_document(g, name=name).render())               # palate author
    write("playbook.md", optimize(g, name=name, jev=JEV_CLIENT)[0].render())   # palate optimize
    made = ["CLAUDE.md", "doc.md", "playbook.md"]
    if deep:
        checkout = ensure_checkout(repo) if have("claude") else None
        if checkout:
            from palate.deep import author_deep
            log("deep: Claude Code reads the repo and writes prose + snippets (spends credits)…")
            write("deep.md", author_deep(g, checkout, name=name, jev=JEV_CLIENT).render())
            made.append("deep.md")
        else:
            log("SKIP deep.md: needs the `claude` CLI (and git to fetch a checkout)")
    return g.stats(), made


def run_migration(repo: dict) -> "dict | None":
    """Almanac: scan the checkout for deprecated/breaking dependency usage and write a
    migration nudge into the repo's playbook dir."""
    checkout = ensure_checkout(repo)
    if not checkout:
        log("SKIP migration: no checkout (git needed)")
        return None
    from almanac.manifests import parse_manifests
    from almanac.plan import render_nudge, summarize
    from almanac.scan import scan
    deps = parse_manifests(checkout)
    findings = scan(checkout, deps=deps, jev=JEV_CLIENT)
    out = os.path.join(PLAYBOOKS, repo["name"], "migration.md")
    with open(out, "w") as fh:
        fh.write(render_nudge(findings, deps=deps, repo_name=repo["name"]))
    s = summarize(findings)
    actionable = sum(1 for f in findings if f.confidence != "low")
    log(f"almanac: {actionable} actionable finding(s) -> playbooks/{repo['name']}/migration.md")
    return s


def ensure_full_checkout(repo: dict) -> "str | None":
    """A full (non-shallow) checkout under .work/<name>-full — Crucible needs history."""
    if not have("git"):
        return None
    dest = os.path.join(WORK, repo["name"] + "-full")
    if not os.path.isdir(dest):
        os.makedirs(WORK, exist_ok=True)
        log(f"cloning {repo['url']} (full history, for --tasks)")
        if subprocess.run(["git", "clone", repo["url"], dest], capture_output=True).returncode:
            return None
    return dest


def run_tasks(repo: dict) -> "int | None":
    """Crucible: mine the repo's history into verifiable RL tasks (SWE-bench-style JSONL)."""
    co = ensure_full_checkout(repo)
    if not co:
        log("SKIP tasks: git needed")
        return None
    from crucible.export import write_jsonl
    from crucible.gitmine import mine
    from crucible.tasks import build_tasks
    tasks = build_tasks(mine(co, limit=500), repo=repo["name"], jev=JEV_CLIENT)
    out = os.path.join(PLAYBOOKS, repo["name"], "tasks.jsonl")
    write_jsonl(tasks, out, repo_dir=co)
    log(f"crucible: {len(tasks)} RL tasks -> playbooks/{repo['name']}/tasks.jsonl")
    return len(tasks)


def main() -> None:
    ap = argparse.ArgumentParser(description="Build agent context for Swiggy OSS repos (Cartograph + Palate + Almanac + Crucible)")
    ap.add_argument("--deep", action="store_true", help="also author deep.md via Claude Code (spends credits)")
    ap.add_argument("--migrate", action="store_true", help="also scan deps with Almanac and write migration.md")
    ap.add_argument("--tasks", action="store_true", help="also mine RL tasks with Crucible (full clone) -> tasks.jsonl")
    ap.add_argument("--only", nargs="*", help="restrict to these repo names")
    ap.add_argument("--jev", action="store_true",
                    help="use Jev (System One) in every seam: noise pruning, scan confirmation, task triage (needs TYPESAFE_API_KEY)")
    args = ap.parse_args()
    global JEV_CLIENT
    if args.jev:
        from jev import Jev
        JEV_CLIENT = Jev.from_env()
        print("jev: on" if JEV_CLIENT else "jev: TYPESAFE_API_KEY not set — running without it (copy .env.example)")

    rule("Cartograph + Palate — playbooks for Swiggy OSS repos" + (" (+ Jev)" if JEV_CLIENT else ""))
    print("repo -> scip index -> cartograph graph -> palate {mine, author, optimize"
          + (", author --deep" if args.deep else "") + "}")
    summary = []
    for repo in REPOS:
        if args.only and repo["name"] not in args.only:
            continue
        rule(f"{repo['name']}  ({repo['lang']})")
        gp = build_graph(repo)
        if not gp:
            summary.append((repo["name"], repo["lang"], "—", "skipped (no graph)")); continue
        stats, made = build_playbooks(repo, gp, args.deep)
        if args.migrate:
            if run_migration(repo) is not None:
                made.append("migration.md")
        if args.tasks:
            if run_tasks(repo) is not None:
                made.append("tasks.jsonl")
        log(f"{stats['nodes']} nodes, {stats['edges']} edges -> playbooks/{repo['name']}/")
        summary.append((repo["name"], repo["lang"], str(stats["nodes"]), ", ".join(made)))

    rule("summary")
    print(f"  {'repo':<16}{'lang':<12}{'nodes':<7}artifacts")
    for name, lang, n, made in summary:
        print(f"  {name:<16}{lang:<12}{n:<7}{made}")
    print(f"\nplaybooks under {os.path.relpath(PLAYBOOKS)}/ — see {os.path.relpath(PLAYBOOKS)}/README.md")
    print("wire a CLAUDE.md into Claude Code (it reads it automatically) or opencode (AGENTS.md).")


if __name__ == "__main__":
    main()
