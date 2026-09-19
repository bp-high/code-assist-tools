"""Almanac's Jev (System One) seams with FakeJev: fuzzy-hit confirmation in scan,
changelog-line classification, and the codemod safety gate. No network, no key."""
from conftest import SAMPLE

from almanac.changelog import extract_candidates
from almanac.fix import apply_codemods
from almanac.judgments import classify_changelog, confirm_findings, judge_codemods
from almanac.scan import scan
from jev import FakeJev


# --- scan: confirm / drop fuzzy hits ---------------------------------------

def test_scan_captures_context_for_judgment():
    f = next(f for f in scan(SAMPLE) if f.rule_id == "pandas.append")
    assert "pd.DataFrame" in f.context and f.raw_severity == "high" and f.jev_p == -1.0


def test_confirm_promotes_and_restores_severity():
    fake = FakeJev(default_noul=0.93)
    findings = scan(SAMPLE, jev=fake)
    f = next(f for f in findings if f.rule_id == "pandas.append")
    assert f.confidence == "medium" and f.severity == "high" and f.jev_p == 0.93
    assert "confirmed by Jev" in f.why
    sent = fake.calls[0]["state"]["findings"][0]
    assert {"code", "context", "package", "symbol", "deprecation"} <= set(sent)


def test_confirm_drops_clear_non_matches_and_keeps_uncertain(tmp_path):
    (tmp_path / "m.py").write_text("import pandas as pd\nxs = []\nxs.append(1)\ndf = pd.DataFrame()\ndf.append(2)\n")
    def fn(state, qs):
        return {f"real_{i}": (0.05 if "xs.append" in c["code"] else 0.5)
                for i, c in enumerate(state["findings"])}
    findings = scan(str(tmp_path), jev=FakeJev(fn=fn))
    codes = [f.code for f in findings if f.rule_id == "pandas.append"]
    assert codes == ["df.append(2)"]                       # list.append dropped
    assert next(f for f in findings if f.rule_id == "pandas.append").confidence == "low"   # 0.5: still for a human


def test_confirm_findings_only_low_confidence_are_asked():
    fake = FakeJev(default_noul=0.9)
    findings = scan(SAMPLE, jev=fake)
    asked = sum(len(c["state"]["findings"]) for c in fake.calls)
    assert asked == sum(1 for f in findings if f.jev_p >= 0)
    assert all(f.jev_p < 0 for f in findings if f.rule_id == "numpy.scalar-aliases")   # high-confidence rule: not judged


def test_scan_survives_jev_failure():
    class Broken:
        def ask(self, *a, **k): raise RuntimeError("503")
    assert len(scan(SAMPLE, jev=Broken())) == len(scan(SAMPLE))


# --- changelog classification ----------------------------------------------

def test_classify_changelog_drops_non_api_lines_and_sets_kind():
    cands = [{"symbol": "DataFrame.append", "kind": "removal", "_raw": "Removed `DataFrame.append`", "confidence": "low"},
             {"symbol": "io.speed", "kind": "deprecation", "_raw": "`io.speed` improved 2x", "confidence": "low"},
             {"symbol": "feval", "kind": "deprecation", "_raw": "`feval` renamed to `custom_metric`", "confidence": "low"}]
    fake = FakeJev(choices={"kind_0": "removal", "kind_1": "not_api_change", "kind_2": "param_rename"})
    kept = classify_changelog(cands, fake)
    assert [c["symbol"] for c in kept] == ["DataFrame.append", "feval"]
    assert kept[1]["kind"] == "param_rename" and kept[0]["confidence"] == "medium"
    assert kept[0]["jev_confidence"] == 0.9


def test_extract_candidates_with_jev():
    text = "## 2.0.0\n- Removed `DataFrame.append`; use `concat` instead.\n- `read_csv` is now faster.\n"
    fake = FakeJev(fn=lambda state, qs: {f"kind_{i}": ("not_api_change" if "faster" in l["text"] else "removal")
                                         for i, l in enumerate(state["lines"])})
    cands = extract_candidates(text, "pandas", jev=fake)
    assert [c["symbol"] for c in cands] == ["DataFrame.append"]


def test_classify_low_confidence_is_kept_but_marked():
    cands = [{"symbol": "x", "kind": "deprecation", "_raw": "maybe x", "confidence": "low"}]
    kept = classify_changelog(cands, FakeJev(choices={"kind_0": "not_api_change"}, confidence=0.4))
    assert len(kept) == 1 and kept[0]["confidence"] == "low"     # unsure -> keep for a human


# --- codemod safety gate ---------------------------------------------------

def test_codemod_gate_holds_unsafe_edits(tmp_path):
    src = tmp_path / "m.py"
    src.write_text("for k, v in df.iteritems():\n    x = xgb.cv(p, d, feval=score)\n")
    findings = scan(str(tmp_path))
    fake = FakeJev(fn=lambda state, qs: {f"safe_{i}": (0.1 if "feval" in e["before"] else 0.95)
                                         for i, e in enumerate(state["edits"])})
    edits = apply_codemods(str(tmp_path), findings, dry_run=False, jev=fake)
    out = src.read_text()
    assert ".items()" in out and "feval=score" in out          # safe applied, unsafe held
    held = [e for e in edits if not e.safe]
    assert len(held) == 1 and "feval" in held[0].before and held[0].p_safe == 0.1
    assert all(e.p_safe >= 0 for e in edits)


def test_judge_codemods_shape():
    from almanac.fix import Edit
    probs = judge_codemods([Edit("a.py", 1, "df.iteritems()", "df.items()")], FakeJev(default_noul=0.8))
    assert probs == {0: 0.8}
