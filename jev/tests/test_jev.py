"""jev: request shape, answer parsing, retries, usage ledger, FakeJev, agent seams."""
import io
import json

import pytest

from jev import Answers, FakeJev, Jev, JevError, batched, choice, noul, score
from jev.agent import GuardDecision, guard, hook_main, route_model


# --- questions -------------------------------------------------------------

def test_question_builders():
    assert noul("q?") == {"type": "noul", "instructions": "q?"}
    assert noul("q?", true="yes means")["criteria"] == {"true": "yes means"}
    assert choice("pick", ["a", "b"])["criteria"] == {"a": None, "b": None}
    assert score("rate", ["lo", "hi"])["criteria"] == ["lo", "hi"]
    with pytest.raises(ValueError):
        score("rate", ["only"])


# --- client over a fake transport -----------------------------------------

def _transport(responses):
    """Scripted transport: pops (status, body) per call and records requests."""
    calls = []

    def t(url, headers, body, timeout):
        calls.append((url, headers, json.loads(body)))
        status, payload = responses.pop(0)
        return status, json.dumps(payload).encode()
    t.calls = calls
    return t


def test_ask_sends_documented_shape_and_parses_answers():
    resp = {"model": "jev-1.13.0",
            "answers": {"urgent": {"type": "noul", "noul": 0.92},
                        "dept": {"type": "choice", "choice": "technical",
                                 "probabilities": {"billing": 0.1, "technical": 0.9}, "confidence": 0.8},
                        "heat": {"type": "score", "score": 1.6, "legend": {"0": "calm", "1": "hot"},
                                 "probabilities": {"0": 0.2, "1": 0.8}, "confidence": 0.7}},
            "usage": {"input_tokens": 312, "output_tokens": 48}}
    t = _transport([(200, resp)])
    j = Jev(api_key="k", transport=t)
    a = j.ask({"msg": "help"}, {"urgent": noul("u?"), "dept": choice("d?", ["billing", "technical"]),
                                "heat": score("h?", ["calm", "hot"])})
    url, headers, body = t.calls[0]
    assert url.endswith("/v1/systemone") and headers["Authorization"] == "Bearer k"
    assert body["model"] == "jev-latest" and body["state"] == {"msg": "help"}
    assert set(body["questions"]) == {"urgent", "dept", "heat"}
    assert a.noul("urgent") == 0.92 and a.choice("dept") == "technical"
    assert a.confidence("dept") == 0.8 and a.score("heat") == 1.6
    assert a["dept"].p == 0.9 and a.model == "jev-1.13.0"
    assert j.usage.requests == 1 and j.usage.input_tokens == 312 and j.usage.cost_usd > 0


def test_retries_on_overload_then_succeeds(monkeypatch):
    monkeypatch.setattr("jev.client.time.sleep", lambda s: None)
    t = _transport([(529, {"error": "overloaded"}), (429, {"error": "rate"}),
                    (200, {"model": "m", "answers": {"x": {"type": "noul", "noul": 0.1}}, "usage": {}})])
    j = Jev(api_key="k", transport=t, retries=3)
    assert j.ask("s", {"x": noul("?")}).noul("x") == 0.1
    assert len(t.calls) == 3


def test_auth_error_raises():
    t = _transport([(401, {"error": "bad key"})])
    with pytest.raises(JevError):
        Jev(api_key="k", transport=t).ask("s", {"x": noul("?")})


def test_from_env_none_without_key(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    assert Jev.from_env() is None and not Jev.available()
    monkeypatch.setenv("TYPESAFE_API_KEY", "abc")
    assert Jev.from_env().api_key == "abc"


def test_empty_questions_short_circuit():
    j = Jev(api_key="k", transport=_transport([]))
    assert len(j.ask("s", {})) == 0


def test_batched():
    assert list(batched(range(5), 2)) == [[0, 1], [2, 3], [4]]
    assert list(batched([], 3)) == []


# --- FakeJev ---------------------------------------------------------------

def test_fake_jev_scripting_and_prefix_keys():
    f = FakeJev(nouls={"rel_*": 0.9, "rel_2": 0.1}, choices={"kind": "bugfix"}, scores={"d": 2})
    a = f.ask({"x": 1}, {"rel_1": noul("?"), "rel_2": noul("?"), "kind": choice("k", ["feature", "bugfix"]),
                         "d": score("d", ["a", "b", "c"]), "other": noul("?")})
    assert a.noul("rel_1") == 0.9 and a.noul("rel_2") == 0.1 and a.noul("other") == 0.5
    assert a.choice("kind") == "bugfix" and a.probabilities("kind")["bugfix"] == 0.9
    assert a.score("d") == 2 and a["d"].legend["2"] == "c"
    assert f.calls[0]["state"] == {"x": 1} and f.usage.requests == 1


def test_fake_jev_fn_override():
    f = FakeJev(fn=lambda state, qs: {"p": 0.75})
    assert f.ask("s", {"p": noul("?")}).noul("p") == 0.75


# --- agent seams -----------------------------------------------------------

def test_route_model_maps_shape_to_tier_and_gates_on_confidence():
    assert route_model("who calls FlushDB", FakeJev(choices={"shape": "lookup"})).model == "haiku"
    assert route_model("refactor payments", FakeJev(choices={"shape": "cross_cutting"})).model == "opus"
    r = route_model("x", FakeJev(choices={"shape": "lookup"}, confidence=0.3))
    assert r.model is None and "low confidence" in r.reason


def test_route_model_never_raises():
    class Broken:
        def ask(self, *a, **k): raise RuntimeError("boom")
    assert route_model("x", Broken()).model is None


def test_guard_blocks_destructive_and_passes_other_tools():
    danger = FakeJev(nouls={"destructive": 0.95, "exfil": 0.0})
    d = guard("Bash", {"command": "git reset --hard && rm -rf /"}, danger)
    assert not d.allow and d.p_destructive == 0.95
    safe = FakeJev(nouls={"destructive": 0.02, "exfil": 0.01})
    assert guard("Bash", {"command": "go test ./..."}, safe).allow
    assert guard("Read", {"file_path": "x"}, danger).allow      # not judged


def test_hook_main_exit_codes(monkeypatch):
    err = io.StringIO()
    ev = json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -rf ~"}, "cwd": "/w"})
    assert hook_main(io.StringIO(ev), io.StringIO(), err, jev=FakeJev(nouls={"destructive": 0.9})) == 2
    assert "blocked" in err.getvalue()
    assert hook_main(io.StringIO(ev), io.StringIO(), io.StringIO(), jev=FakeJev(nouls={"destructive": 0.1})) == 0
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("JEV_GUARD_FAIL_CLOSED", raising=False)
    assert hook_main(io.StringIO(ev), io.StringIO(), io.StringIO()) == 0      # no key -> fail-open
    monkeypatch.setenv("JEV_GUARD_FAIL_CLOSED", "1")
    assert hook_main(io.StringIO(ev), io.StringIO(), io.StringIO()) == 2


# --- the real urllib transport against a local HTTP server ---------------------

def test_urllib_transport_end_to_end():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            seen["path"] = self.path
            seen["auth"] = self.headers.get("Authorization")
            seen["body"] = json.loads(self.rfile.read(n))
            if seen.setdefault("calls", 0) == 0:          # first call: overloaded -> client retries
                seen["calls"] += 1
                self.send_response(529); self.end_headers(); self.wfile.write(b"{}")
                return
            out = json.dumps({"model": "jev-1.13.0", "answers": {"ok": {"type": "noul", "noul": 0.66}},
                              "usage": {"input_tokens": 20, "output_tokens": 1}}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)

        def log_message(self, *a): pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
    try:
        import jev.client as c
        orig = c.time.sleep; c.time.sleep = lambda s: None
        try:
            j = Jev(api_key="k", base_url=f"http://127.0.0.1:{srv.server_port}", retries=2)
            a = j.ask({"x": 1}, {"ok": noul("?")})
        finally:
            c.time.sleep = orig
        assert a.noul("ok") == 0.66 and a.model == "jev-1.13.0"
        assert seen["path"] == "/v1/systemone" and seen["auth"] == "Bearer k"
        assert seen["body"]["questions"]["ok"]["type"] == "noul" and seen["body"]["model"] == "jev-latest"
        assert j.usage.input_tokens == 20
    finally:
        srv.shutdown(); srv.server_close()
