"""Palate: standalone (no cartograph import), convention mining, the playbook
artifact, the GEPA-style optimizer, and the reflection seam (with a deterministic
FakeReflector so the GEPA path is tested without spending credits)."""
from conftest import SAMPLE

from palate.conventions import build_seed_playbook, mine_conventions
from palate.graph import CodeGraph, tasks_from_snapshot
from palate.optimize import CoverageEvaluator, optimize, pareto_front
from palate.playbook import BASE_PREAMBLE, Playbook, Rule
from palate.reflect import _extract_json_array


def _graph():
    return CodeGraph.load(SAMPLE)


# --- standalone / graph ----------------------------------------------------

def test_runs_without_cartograph():
    import sys
    assert "cartograph" not in sys.modules  # never imported on the standalone path
    assert _graph().stats()["nodes"] > 0


def test_tasks_generated_from_snapshot():
    tasks = tasks_from_snapshot(_graph().snapshot())
    assert tasks and all(len(t.gold) >= 2 for t in tasks)


# --- mining ----------------------------------------------------------------

def test_mine_finds_interface_and_layout():
    convs = mine_conventions(_graph())
    kinds = {c.kind for c in convs}
    assert {"interface", "layout"} <= kinds
    iface = next(c for c in convs if c.id == "iface:Assertion")
    assert iface.weight >= 2 and len(iface.covers) >= 3


def test_conventions_sorted_by_evidence():
    convs = mine_conventions(_graph())
    assert all(convs[i].weight >= convs[i + 1].weight for i in range(len(convs) - 1))


def test_statements_are_clean_imperative():
    # no leaked evidence counts ("(N symbols there)", "N follow this", "existing:")
    for c in mine_conventions(_graph()):
        assert "symbols there" not in c.statement
        assert "follow this" not in c.statement
        assert "existing:" not in c.statement


def test_filters_generated_code_and_boilerplate_interfaces():
    from palate.graph import CodeGraph
    nodes = [
        {"id": "f:gen", "kind": "File", "name": "hello.pb.go", "attrs": {"path": "pkg/x/hello.pb.go"}},
        {"id": "f:real", "kind": "File", "name": "svc.go", "attrs": {"path": "pkg/x/svc.go"}},
        {"id": "if:ProtoMessage", "kind": "Symbol", "name": "ProtoMessage", "attrs": {}},
        {"id": "if:Cleaner", "kind": "Symbol", "name": "Cleaner", "attrs": {}},
        {"id": "s:HelloReq", "kind": "Symbol", "name": "HelloRequest", "attrs": {"path": "pkg/x/hello.pb.go"}},
        {"id": "s:HelloResp", "kind": "Symbol", "name": "HelloResponse", "attrs": {"path": "pkg/x/hello.pb.go"}},
        {"id": "s:A", "kind": "Symbol", "name": "FlushA", "attrs": {"path": "pkg/x/svc.go"}},
        {"id": "s:B", "kind": "Symbol", "name": "FlushB", "attrs": {"path": "pkg/x/svc.go"}},
    ]
    edges = [
        {"src": "s:HelloReq", "dst": "if:ProtoMessage", "kind": "IMPLEMENTS"},
        {"src": "s:HelloResp", "dst": "if:ProtoMessage", "kind": "IMPLEMENTS"},
        {"src": "s:A", "dst": "if:Cleaner", "kind": "IMPLEMENTS"},
        {"src": "s:B", "dst": "if:Cleaner", "kind": "IMPLEMENTS"},
    ]
    convs = mine_conventions(CodeGraph(nodes, edges))
    ids = {c.id for c in convs}
    assert "iface:ProtoMessage" not in ids       # boilerplate interface dropped
    assert "iface:Cleaner" in ids                 # real interface kept (authored impls)


def test_conventions_deduped():
    convs = mine_conventions(_graph())
    assert len({c.id for c in convs}) == len(convs)
    assert len({c.statement for c in convs}) == len(convs)


# --- playbook --------------------------------------------------------------

def test_playbook_tokens_render_replace():
    pb = Playbook("X", BASE_PREAMBLE, [Rule("r1", "Implement the Cleaner interface.", ("iface:Cleaner",))])
    assert pb.tokens > 0 and "iface:Cleaner" in pb.covered()
    assert "house style" in pb.render()
    rewritten = pb.replace(Rule("r1", "Implement Cleaner.", ("iface:Cleaner",)))
    assert rewritten.tokens < pb.tokens and len(rewritten.rules) == 1  # same id, shorter


# --- evaluator + pareto ----------------------------------------------------

def test_coverage_evaluator_rewards_coverage():
    g = _graph()
    convs = mine_conventions(g)
    seed = build_seed_playbook(g)
    ev = CoverageEvaluator(g, convs, lam=0.15, token_ref=max(seed.tokens, 1))
    assert ev.evaluate(seed).accuracy == 1.0
    assert ev.evaluate(seed).accuracy > ev.evaluate(Playbook("X", BASE_PREAMBLE, [])).accuracy


def test_pareto_front_keeps_nondominated():
    class R:
        def __init__(self, a, t): self.accuracy, self.tokens = a, t
    items = [("a", R(1.0, 300)), ("b", R(0.8, 100)), ("c", R(0.8, 200))]
    front = {pb for pb, _ in pareto_front(items)}
    assert "a" in front and "b" in front and "c" not in front


# --- optimizer -------------------------------------------------------------

def test_optimize_beats_baselines_and_is_deterministic():
    pb, rep = optimize(_graph())
    assert rep.optimized.score >= rep.generic.score
    assert rep.optimized.score >= rep.dump_all.score
    assert rep.optimized.tokens <= rep.dump_all.tokens
    b = optimize(_graph())[1]
    assert (rep.optimized.accuracy, rep.optimized.tokens) == (b.optimized.accuracy, b.optimized.tokens)


# --- GEPA reflection path (deterministic fake, no claude) ------------------

class FakeReflector:
    """Stand-in for ClaudeReflector: rewrites the longest rule to a shorter text with
    the same tag — i.e. same coverage, fewer tokens. A good reflective edit should be
    picked up by the optimizer."""
    def reflect(self, playbook, weak):
        if not playbook.rules:
            return []
        longest = max(playbook.rules, key=lambda r: r.tokens)
        return [Rule(longest.id, "Keep it short.", longest.tags, source="llm")]


def test_reflector_edits_flow_through_optimizer():
    _, base = optimize(_graph())
    _, refl = optimize(_graph(), reflector=FakeReflector())
    assert refl.reflected > 0                       # reflector candidates were tried
    assert refl.optimized.tokens <= base.optimized.tokens   # a good edit isn't rejected


def test_extract_json_array_is_lenient():
    text = 'Sure! Here:\n[{"id":"r1","text":"Use the logger.","tags":["x"]}]\nHope that helps.'
    out = _extract_json_array(text)
    assert out and out[0]["id"] == "r1"


# --- deeper structured document --------------------------------------------

def test_structured_document_has_sections():
    from palate.document import build_document
    doc = build_document(_graph(), name="sample")
    titles = [s.title for s in doc.sections]
    assert "Project map" in titles
    assert any("Extension points" in t for t in titles)
    md = doc.render()
    assert "house style & architecture" in md and "| Area | Path |" in md


def test_method_artifacts_filtered_from_interfaces():
    # an "interface" whose implementers all share its name is a method -> dropped
    from palate.conventions import looks_like_method
    assert looks_like_method("Start", ["Start", "Start", "Start"])
    assert not looks_like_method("Cleaner", ["FlushDB", "MockCleaner"])


def test_extension_points_cite_real_files():
    from palate.document import build_document
    doc = build_document(_graph(), name="sample")
    ext = next(s for s in doc.sections if "Extension points" in s.title)
    assert "implement" in ext.body.lower()
    assert ext.evidence.get("files") is not None
