"""Retrieval and ranking over the code graph.

The graph is an unfair advantage most code retrievers don't have, so it is used as
a ranking *prior*, not just a lookup. The pipeline is the standard hybrid stack with
a graph channel bolted on:

    recall  = BM25 (lexical) + dense embeddings + personalized PageRank (graph)
    fuse    = reciprocal rank fusion
    rerank  = linear model over structural + trace features (+ an optional `judge`
              feature: a System One relevance probability per candidate, see
              judgments.RelevanceJudge)

Every channel is pure-stdlib so it runs offline and deterministically. The pluggable
seams for production are the Embedder (swap the hashing default for a real
code-embedding model), the reranker weights (learn them from graph-generated QA;
see eval_retrieval.train_reranker) and the judge (Jev). The ablation toggles let
eval_retrieval prove each channel earns its cost."""
from __future__ import annotations

import math
import re
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Optional, Protocol


def _stable_hash(s: str) -> int:
    """Process-stable hash. Python's builtin hash() is salted per run
    (PYTHONHASHSEED), which would make the dense channel irreproducible."""
    return zlib.crc32(s.encode())

from .graphstore import GraphStore
from .models import est_tokens

# Node kinds worth returning from search (files/packages/repos are navigational).
SEARCHABLE = {"Symbol", "Endpoint", "Service", "Message", "DataStore", "Topic"}

# Undirected edge weights for graph proximity. Structural call/impl edges pull
# hardest; contract edges connect across services; observed edges are scaled by
# traffic at build time. Tunable, and the rerank layer re-weights anyway.
EDGE_WEIGHTS = {
    "CALLS": 1.0, "IMPLEMENTS": 0.9, "DEFINES": 0.6, "IMPORTS": 0.3,
    "EXPOSES": 0.8, "CONSUMES": 0.8, "ACCEPTS": 0.7, "RETURNS": 0.7,
    "PRODUCES": 0.6, "SUBSCRIBES": 0.6, "READS": 0.5, "WRITES": 0.5,
    "DEPENDS_ON": 0.7, "OBSERVED_DEPENDS_ON": 0.9,
}
_DEFAULT_EDGE_WEIGHT = 0.4


# --- tokenization ----------------------------------------------------------

_WORD = re.compile(r"[A-Za-z0-9]+")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")


def tokenize(text: str) -> list[str]:
    """Identifier-aware tokenizer: splits camelCase, snake_case, and paths so
    `FlushDB` -> [flush, db] and `canned/redis.go` -> [canned, redis, go]."""
    out: list[str] = []
    for word in _WORD.findall(text or ""):
        pieces = _CAMEL.findall(word) or [word]
        out.extend(p.lower() for p in pieces if p)
    return out


# --- BM25 (lexical recall) -------------------------------------------------

class BM25:
    """Okapi BM25 over the node corpus. Stdlib; fine at prototype/service scale."""

    def __init__(self, docs: dict[str, list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = docs
        self.doc_len = {d: len(t) for d, t in docs.items()}
        self.avgdl = (sum(self.doc_len.values()) / len(docs)) if docs else 0.0
        self.tf: dict[str, Counter] = {d: Counter(t) for d, t in docs.items()}
        df: Counter = Counter()
        for toks in self.tf.values():
            df.update(toks.keys())
        n = len(docs)
        self.idf = {term: math.log(1 + (n - f + 0.5) / (f + 0.5)) for term, f in df.items()}

    def search(self, query: Iterable[str], limit: int = 20) -> list[tuple[str, float]]:
        q = list(query)
        scores: dict[str, float] = defaultdict(float)
        for term in q:
            idf = self.idf.get(term)
            if idf is None:
                continue
            for d, tf in self.tf.items():
                f = tf.get(term, 0)
                if not f:
                    continue
                denom = f + self.k1 * (1 - self.b + self.b * self.doc_len[d] / (self.avgdl or 1))
                scores[d] += idf * (f * (self.k1 + 1)) / denom
        return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]


# --- dense recall (pluggable embedder) -------------------------------------

class Embedder(Protocol):
    def embed(self, text: str) -> dict[int, float]: ...


class HashingEmbedder:
    """Dependency-free dense channel: feature-hash subword char n-grams into a
    fixed space, tf-weight, L2-normalize. Not SOTA, but a real semantic-ish signal
    that runs offline. Swap for a code-embedding model in prod (same interface)."""

    def __init__(self, dim: int = 4096, ngram: int = 3):
        self.dim, self.ngram = dim, ngram

    def embed(self, text: str) -> dict[int, float]:
        vec: dict[int, float] = defaultdict(float)
        for tok in tokenize(text):
            vec[_stable_hash(tok) % self.dim] += 1.0   # whole-token feature
            padded = f"#{tok}#"
            for i in range(len(padded) - self.ngram + 1):
                g = padded[i:i + self.ngram]
                vec[_stable_hash(g) % self.dim] += 0.5  # subword features
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {k: v / norm for k, v in vec.items()}


def cosine(a: dict[int, float], b: dict[int, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(k, 0.0) for k, v in a.items())


class DenseIndex:
    def __init__(self, docs: dict[str, str], embedder: Embedder):
        self.embedder = embedder
        self.vecs = {d: embedder.embed(text) for d, text in docs.items()}

    def search(self, query: str, limit: int = 20) -> list[tuple[str, float]]:
        qv = self.embedder.embed(query)
        scored = [(d, cosine(qv, v)) for d, v in self.vecs.items()]
        scored.sort(key=lambda kv: (-kv[1], kv[0]))
        return [s for s in scored if s[1] > 0][:limit]


# --- graph proximity (personalized PageRank) -------------------------------

def _row_normalize(adj: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for u, nbrs in adj.items():
        s = sum(nbrs.values()) or 1.0
        out[u] = {v: w / s for v, w in nbrs.items()}
    return out


def personalized_pagerank(adj: dict[str, dict[str, float]], seeds: Iterable[str],
                          alpha: float = 0.15, iters: int = 30) -> dict[str, float]:
    """Random walk with restart from `seeds`. High score == graph-close to a seed.
    `adj` is an undirected, weighted, row-normalizable adjacency."""
    seeds = [s for s in seeds if s in adj]
    if not seeds:
        return {}
    trans = _row_normalize(adj)
    restart = {s: 1.0 / len(seeds) for s in seeds}
    rank = dict(restart)
    for _ in range(iters):
        nxt: dict[str, float] = defaultdict(float)
        for u, mass in rank.items():
            spread = (1 - alpha) * mass
            for v, w in trans.get(u, {}).items():
                nxt[v] += spread * w
        for s, r in restart.items():
            nxt[s] += alpha * r
        rank = nxt
    rank.pop(None, None)
    return dict(rank)


def pagerank(adj: dict[str, dict[str, float]], alpha: float = 0.15,
             iters: int = 40) -> dict[str, float]:
    """Global PageRank -> a centrality feature for reranking."""
    nodes = list(adj)
    if not nodes:
        return {}
    return personalized_pagerank(adj, nodes, alpha=alpha, iters=iters)


# --- fusion ----------------------------------------------------------------

def rrf(rankings: list[list[str]], k: int = 60) -> list[tuple[str, float]]:
    """Reciprocal rank fusion of several ranked id lists."""
    scores: dict[str, float] = defaultdict(float)
    for ranking in rankings:
        for rank, nid in enumerate(ranking):
            scores[nid] += 1.0 / (k + rank + 1)
    return sorted(scores.items(), key=lambda kv: -kv[1])


def _normalize(scores: dict[str, float]) -> dict[str, float]:
    if not scores:
        return {}
    hi = max(scores.values()) or 1.0
    return {k: v / hi for k, v in scores.items()}


# --- results + config ------------------------------------------------------

@dataclass
class RetrievalHit:
    node_id: str
    name: str
    kind: str
    score: float
    components: dict = field(default_factory=dict)   # per-channel contributions
    why: str = ""                                    # short human explanation


@dataclass
class RetrievalConfig:
    """Ablation switches. lexical-only is the baseline the JD calls 'not enough'."""
    lexical: bool = True
    dense: bool = True
    graph: bool = True
    rerank: bool = True
    trace: bool = True
    expand_seeds: int = 3      # derive PPR seeds from top recall hits when none given
    candidate_pool: int = 30
    judge: bool = True         # use the judge callable (if one is given) as a feature
    judge_pool: int = 20       # only the top-N pre-judge candidates are judged


@dataclass
class RerankWeights:
    lexical: float = 1.0
    dense: float = 0.8
    ppr: float = 1.4
    centrality: float = 0.5
    name_exact: float = 1.6
    edge_match: float = 0.7
    trace_hot: float = 0.6
    judge: float = 0.0         # System One relevance; 0 keeps offline results identical

    def as_dict(self) -> dict:
        return dict(self.__dict__)


# --- the retriever ---------------------------------------------------------

class HybridRetriever:
    """Recall (BM25 + dense + PPR) -> fuse -> rerank. Built once over a graph
    snapshot, so it works against any backend (in-memory or Kuzu mirror)."""

    def __init__(self, store: GraphStore, embedder: Optional[Embedder] = None,
                 weights: Optional[RerankWeights] = None, judge=None):
        self.weights = weights or RerankWeights()
        self.judge = judge     # callable(query, [(node_id, text)]) -> {node_id: p}
        snap = store.snapshot()
        self.nodes = {n["id"]: n for n in snap["nodes"]}
        self.text = {nid: self._doc_text(n) for nid, n in self.nodes.items()}

        corpus = {nid: t for nid, t in self.text.items()
                  if self.nodes[nid]["kind"] in SEARCHABLE}
        self.bm25 = BM25({nid: tokenize(t) for nid, t in corpus.items()})
        self.dense = DenseIndex(corpus, embedder or HashingEmbedder())

        # undirected weighted adjacency + per-node incident edges for features
        self.adj: dict[str, dict[str, float]] = defaultdict(dict)
        self.incident: dict[str, list[dict]] = defaultdict(list)
        for nid in self.nodes:
            self.adj.setdefault(nid, {})
        for e in snap["edges"]:
            w = EDGE_WEIGHTS.get(e["kind"], _DEFAULT_EDGE_WEIGHT)
            if e["kind"] == "OBSERVED_DEPENDS_ON":
                w *= 1.0 + math.log1p((e.get("attrs", {}) or {}).get("call_count", 0) or 0) / 10.0
            self.adj[e["src"]][e["dst"]] = max(self.adj[e["src"]].get(e["dst"], 0), w)
            self.adj[e["dst"]][e["src"]] = max(self.adj[e["dst"]].get(e["src"], 0), w)
            self.incident[e["src"]].append(e)
            self.incident[e["dst"]].append(e)
        self.centrality = _normalize(pagerank(self.adj))

    @staticmethod
    def _doc_text(n: dict) -> str:
        a = n.get("attrs", {}) or {}
        return " ".join(str(x) for x in (
            n.get("name", ""), a.get("signature", ""), a.get("path", ""),
            n.get("kind", ""), a.get("package", ""), a.get("engine", "")) if x)

    def _trace_hotness(self, nid: str) -> float:
        best = 0.0
        for e in self.incident.get(nid, []):
            if e["kind"] == "OBSERVED_DEPENDS_ON":
                best = max(best, (e.get("attrs", {}) or {}).get("call_count", 0) or 0)
        return math.log1p(best) / 12.0 if best else 0.0

    def _edge_match(self, nid: str, seeds: set[str]) -> float:
        return 1.0 if any(e["src"] in seeds or e["dst"] in seeds
                          for e in self.incident.get(nid, [])) else 0.0

    def search(self, query: str, seeds: Optional[Iterable[str]] = None,
               limit: int = 10, config: Optional[RetrievalConfig] = None,
               weights: Optional[RerankWeights] = None, judge=None) -> list[RetrievalHit]:
        cfg = config or RetrievalConfig()
        wts = weights or self.weights
        judge = judge if judge is not None else self.judge
        q_tokens = tokenize(query)

        lex = dict(self.bm25.search(q_tokens, cfg.candidate_pool)) if cfg.lexical else {}
        den = dict(self.dense.search(query, cfg.candidate_pool)) if cfg.dense else {}

        seed_set = set(seeds or [])
        if cfg.graph and not seed_set and cfg.expand_seeds:
            # agentic flow: when the caller gives no seed, derive them from the
            # strongest recall hits, then expand through the graph.
            fused = rrf([[d for d, _ in sorted(lex.items(), key=lambda kv: -kv[1])],
                         [d for d, _ in sorted(den.items(), key=lambda kv: -kv[1])]])
            seed_set = {d for d, _ in fused[:cfg.expand_seeds]}
        ppr = _normalize(personalized_pagerank(self.adj, seed_set)) if cfg.graph else {}

        candidates = set(lex) | set(den) | {n for n in ppr if self.nodes[n]["kind"] in SEARCHABLE}
        candidates |= seed_set
        if not candidates:
            return []

        lexn, denn = _normalize(lex), _normalize(den)
        scored: list[tuple[str, float, dict]] = []
        for nid in sorted(candidates):   # sorted: stable across PYTHONHASHSEED
            comp = {
                "lexical": lexn.get(nid, 0.0) if cfg.lexical else 0.0,
                "dense": denn.get(nid, 0.0) if cfg.dense else 0.0,
                "ppr": ppr.get(nid, 0.0) if cfg.graph else 0.0,
                "centrality": self.centrality.get(nid, 0.0),
                "name_exact": 1.0 if query.strip().lower() == self.nodes[nid]["name"].lower() else 0.0,
                "edge_match": self._edge_match(nid, seed_set) if seed_set else 0.0,
                "trace_hot": self._trace_hotness(nid) if cfg.trace else 0.0,
            }
            comp["judge"] = 0.0
            if cfg.rerank:
                w = wts.as_dict()
                score = sum(w[f] * comp[f] for f in w)
            else:
                # no learned rerank: fuse the enabled channels by RRF-ish sum
                score = comp["lexical"] + comp["dense"] + comp["ppr"]
            scored.append((nid, score, comp))

        scored.sort(key=lambda x: (-x[1], x[0]))   # node_id tiebreak -> deterministic

        # judge stage: a System One relevance probability for the top pool, weighted in.
        jw = wts.judge if cfg.rerank else 1.0
        if judge is not None and cfg.judge and jw and scored:
            pool = scored[:cfg.judge_pool]
            probs = judge(query, [(nid, self.text[nid]) for nid, _, _ in pool]) or {}
            rescored = []
            for nid, score, comp in pool:
                p = float(probs.get(nid, 0.0))
                comp["judge"] = p
                rescored.append((nid, score + jw * p, comp))
            scored = sorted(rescored, key=lambda x: (-x[1], x[0])) + scored[cfg.judge_pool:]
        hits = []
        for nid, score, comp in scored[:limit]:
            n = self.nodes[nid]
            hits.append(RetrievalHit(nid, n["name"], n["kind"], round(score, 4), comp,
                                     _explain(comp)))
        return hits

    # --- structural similarity (find similar implementation patterns) ------

    def structural_signature(self, nid: str) -> Counter:
        """Edge-type + neighbor-kind histogram. Captures 'shape' (e.g. a Cleaner
        that WRITES a datastore) independent of names, for pattern search."""
        sig: Counter = Counter()
        for e in self.incident.get(nid, []):
            other = e["dst"] if e["src"] == nid else e["src"]
            direction = "out" if e["src"] == nid else "in"
            sig[f"{direction}:{e['kind']}"] += 1
            ok = self.nodes.get(other, {}).get("kind")
            if ok:
                sig[f"kind:{ok}"] += 1
        return sig

    def find_similar(self, nid: str, limit: int = 5) -> list[RetrievalHit]:
        if nid not in self.nodes:
            return []
        target = self.structural_signature(nid)
        tnorm = math.sqrt(sum(v * v for v in target.values())) or 1.0
        kind = self.nodes[nid]["kind"]
        scored = []
        for other, n in self.nodes.items():
            if other == nid or n["kind"] != kind:
                continue
            sig = self.structural_signature(other)
            onorm = math.sqrt(sum(v * v for v in sig.values())) or 1.0
            dot = sum(c * sig.get(k, 0) for k, c in target.items())
            sim = dot / (tnorm * onorm)
            if sim > 0:
                scored.append((other, sim))
        scored.sort(key=lambda kv: (-kv[1], kv[0]))
        return [RetrievalHit(o, self.nodes[o]["name"], self.nodes[o]["kind"], round(s, 4),
                             {"structural": round(s, 4)}, "structurally similar")
                for o, s in scored[:limit]]


def _explain(comp: dict) -> str:
    parts = sorted(((v, k) for k, v in comp.items() if v > 0), reverse=True)[:3]
    return ", ".join(f"{k}={v:.2f}" for v, k in parts) or "weak match"
