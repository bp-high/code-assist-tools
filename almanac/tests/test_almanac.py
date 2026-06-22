"""Almanac: versions, manifest parsing, version-aware scan, codemods, changelog ingest."""
import os
import re

from conftest import SAMPLE

from almanac.changelog import extract_candidates
from almanac.fix import apply_codemods
from almanac.knowledge import KnowledgeBase, ge, lt, parse_version
from almanac.manifests import _parse_npm_range, _parse_pip_spec, parse_manifests
from almanac.plan import render_nudge, summarize
from almanac.scan import _classify, scan


# --- versions --------------------------------------------------------------

def test_version_compare():
    assert parse_version("1.24.0") == (1, 24, 0)
    assert ge("1.24", "1.24.0") and ge("2.0", "1.24")
    assert lt("1.23", "1.24") and not lt("1.24", "1.24")


# --- manifests -------------------------------------------------------------

def test_pip_spec_loose_vs_pinned():
    assert _parse_pip_spec(">=1.20") == ("1.20", None, False)        # loose, open upper
    assert _parse_pip_spec("==1.4.0") == ("1.4.0", "1.4.0", True)    # pinned
    lo, up, pin = _parse_pip_spec("~=1.4")                            # compatible release
    assert lo == "1.4" and up == "2" and not pin


def test_npm_caret_tilde():
    assert _parse_npm_range("^1.2.3") == ("1.2.3", "2", False)       # <next major
    assert _parse_npm_range("~1.2.3") == ("1.2.3", "1.3", False)     # <next minor
    assert _parse_npm_range("1.2.3") == ("1.2.3", "1.2.3", True)


def test_parse_sample_manifest():
    deps = {d.name: d for d in parse_manifests(SAMPLE)}
    assert deps["numpy"].open_upper and not deps["numpy"].pinned
    assert deps["scikit-learn"].pinned and not deps["scikit-learn"].open_upper
    assert deps["numpy"].allows("1.24")          # loose range reaches the removal version
    assert not deps["scikit-learn"].allows("1.2")  # pinned at 0.23.2


# --- scan / classify -------------------------------------------------------

def test_scan_sample_project():
    by_rule = {f.rule_id: f for f in scan(SAMPLE)}
    np_f = by_rule["numpy.scalar-aliases"]
    assert np_f.status == "breaks_on_upgrade" and np_f.severity == "high"
    assert by_rule["pandas.iteritems"].status == "breaks_on_upgrade"
    assert by_rule["xgboost.feval-custom-metric"].status == "deprecated"   # no removal version


def test_low_confidence_downgraded():
    # pandas .append( is a low-confidence pattern -> never escalated to high
    f = next(f for f in scan(SAMPLE) if f.rule_id == "pandas.append")
    assert f.severity == "medium" and f.confidence == "low"


def test_classify_pinned_below_removal_is_deprecated():
    kb = KnowledgeBase.load()
    rule = next(r for r in kb.rules if r.id == "pandas.iteritems")  # removed_in 2.0

    class Dep:  # pinned 1.5, safely below removal
        name, raw, lower, upper, pinned, open_upper = "pandas", "==1.5", "1.5", "1.5", True, False
        def allows(self, v): return False
    status, sev, _ = _classify(rule, Dep())
    assert status == "deprecated" and sev == "medium"


# --- codemods --------------------------------------------------------------

def test_codemod_simple_rename(tmp_path):
    src = tmp_path / "m.py"
    src.write_text("for k, v in df.iteritems():\n    x = xgb.cv(p, d, feval=score)\n")
    findings = scan(str(tmp_path))
    edits = apply_codemods(str(tmp_path), findings, dry_run=False)
    out = src.read_text()
    assert ".items()" in out and "custom_metric=score" in out
    assert ".iteritems()" not in out and "feval=score" not in out
    assert len(edits) >= 2


# --- nudge + changelog -----------------------------------------------------

def test_nudge_groups_must_fix():
    nudge = render_nudge(scan(SAMPLE))
    assert "Must-fix" in nudge and "numpy" in nudge


def test_changelog_extract_candidates():
    text = ("## 2.0.0\n- Removed `DataFrame.append`; use `concat` instead.\n"
            "- `iteritems` was renamed.\n## 1.5.0\n- Deprecated `Panel`.\n")
    cands = extract_candidates(text, "pandas")
    syms = {c["symbol"] for c in cands}
    assert "DataFrame.append" in syms
    assert any(c["removed_in"] == "2.0.0" for c in cands)
