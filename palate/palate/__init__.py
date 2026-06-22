"""Palate — a per-codebase agent-config optimizer.

Learns a codebase's conventions ("taste") from a code-graph, renders them into a
playbook (CLAUDE.md), then optimizes that playbook with a GEPA-style reflective,
Pareto loop so repeated agent sessions are cheaper and more on-style.

Standalone: Palate operates on a code-graph *snapshot* (a `{nodes, edges}` JSON), so
it runs with or without Cartograph — point it at a Cartograph `graph.json`, or at any
snapshot your own indexer emits. Pure-stdlib and deterministic; the live seam uses
Claude Code as the LLM summariser / GEPA reflection engine."""

__version__ = "0.1.0"
