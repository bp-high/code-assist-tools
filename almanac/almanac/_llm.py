"""Shared Claude Code seam (used by changelog ingest and auto-fix). Opt-in; spends
Agent-SDK credits. Mirrors the other tools' runner."""
from __future__ import annotations

import json
import subprocess
from typing import Optional


def run_claude(prompt: str, *, model: Optional[str] = None, timeout: int = 180,
               cwd: str = ".", allowed_tools: Optional[str] = None,
               system: str = "Be precise and terse. Output only what is asked.") -> Optional[str]:
    argv = ["claude", "-p", prompt, "--output-format", "json", "--append-system-prompt", system]
    if allowed_tools:
        argv += ["--allowedTools", allowed_tools]
    if model:
        argv += ["--model", model]
    try:
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 and not proc.stdout.strip():
        return None
    try:
        return json.loads(proc.stdout).get("result", "").strip()
    except (json.JSONDecodeError, AttributeError):
        return proc.stdout.strip() or None
