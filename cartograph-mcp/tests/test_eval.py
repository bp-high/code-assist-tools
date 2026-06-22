"""Eval harness: claude -p parser and graph-generated grounding QA."""
import os

from conftest import FIXTURES

from cartograph.eval_runner import parse_claude_result
from cartograph.eval_tasks import generate_grounding_qa
from cartograph.graphstore import InMemoryGraphStore
from cartograph.indexer import build_graph, load_facts_json


def test_parse_claude_result_success():
    payload = ('{"is_error":false,"result":"done","total_cost_usd":0.0214,'
               '"duration_ms":18342,"num_turns":7,'
               '"modelUsage":{"claude-opus-4-8":{"inputTokens":31044,"outputTokens":1390}}}')
    r = parse_claude_result(payload)
    assert r.ok and r.cost_usd == 0.0214 and r.duration_ms == 18342 and r.num_turns == 7
    assert "claude-opus-4-8" in r.model_usage


def test_parse_claude_result_error():
    r = parse_claude_result('{"is_error":true,"result":"boom"}')
    assert not r.ok and r.error == "boom"


def test_grounding_qa_from_graph():
    store = InMemoryGraphStore()
    build_graph(store, load_facts_json(os.path.join(FIXTURES, "grill.facts.json")))
    qa = generate_grounding_qa(store, limit=10)
    assert qa
    callers = [q for q in qa if q.kind == "callers"]
    assert any("Run" in q.answer for q in callers)
