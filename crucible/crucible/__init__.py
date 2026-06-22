"""Crucible — turn a repo's git history into RL/SFT environments for coding agents.

Inspired by HuggingFace's Repo2RLEnv: every code-changing commit is already a labelled
task. Its parent is the starting state, its message is the prompt, its diff is the gold
patch, and the tests it changed are a *verifiable reward*. Crucible mines those commits,
exposes a gymnasium-like env (`reset()` / `step(patch)`), and exports SWE-bench-style
JSONL you can train or evaluate an agent on.

Standalone and pure-stdlib (git via subprocess). Running the tests, git worktrees, and
agent rollouts are the live seams. Pairs with Cartograph (its blast-radius verifier is a
localization reward) and the rest of code-assist-tools."""

__version__ = "0.1.0"
