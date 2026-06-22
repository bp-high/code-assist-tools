"""Mine a repo's commit history into structured Commit records.

`mine` shells out to `git log --numstat` with a parseable format; `parse_log` is the
pure parser (unit-tested against a fixture, no git needed). A Commit carries the SHA,
its parent (the env base state), the subject (the task prompt), and the per-file
add/delete stats (so we can split code from tests)."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from typing import Optional

_US = "\x1f"                       # field separator inside a commit header
_MARK = "@@C@@"                    # line prefix marking a commit header
# numstat below each header: "<added>\t<deleted>\t<path>"
LOG_FORMAT = _MARK + _US.join(["%H", "%P", "%an", "%ad", "%s"])


@dataclass
class FileStat:
    path: str
    added: int
    deleted: int


@dataclass
class Commit:
    sha: str
    parents: list = field(default_factory=list)
    author: str = ""
    date: str = ""
    subject: str = ""
    files: list = field(default_factory=list)   # list[FileStat]

    @property
    def base(self) -> Optional[str]:
        return self.parents[0] if self.parents else None

    @property
    def paths(self) -> list:
        return [f.path for f in self.files]


def _int(x: str) -> int:
    return int(x) if x.isdigit() else 0          # '-' for binary files


def parse_log(text: str) -> list:
    """Parse `git log --numstat --format=LOG_FORMAT` output into Commits."""
    commits: list = []
    cur: Optional[Commit] = None
    for line in text.splitlines():
        if line.startswith(_MARK):
            if cur:
                commits.append(cur)
            parts = line[len(_MARK):].split(_US)
            parts += [""] * (5 - len(parts))
            sha, parents, author, date, subject = parts[:5]
            cur = Commit(sha=sha, parents=parents.split(), author=author,
                         date=date, subject=subject)
        elif cur and "\t" in line:
            a, d, *rest = line.split("\t")
            if rest:
                cur.files.append(FileStat(rest[-1], _int(a), _int(d)))
    if cur:
        commits.append(cur)
    return commits


def mine(repo_dir: str, limit: int = 200, since: Optional[str] = None) -> list:
    """Read the last `limit` non-merge commits from a real repo."""
    argv = ["git", "log", "--no-merges", "--numstat", f"--max-count={limit}",
            "--date=short", f"--format={LOG_FORMAT}"]
    if since:
        argv.append(f"--since={since}")
    try:
        out = subprocess.run(argv, cwd=repo_dir, capture_output=True, text=True, timeout=120)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    return parse_log(out.stdout)


def show_patch(repo_dir: str, sha: str, paths: Optional[list] = None) -> str:
    """The unified diff a commit introduced (optionally restricted to `paths`)."""
    argv = ["git", "show", "--no-color", "--format=", sha]
    if paths:
        argv += ["--", *paths]
    try:
        return subprocess.run(argv, cwd=repo_dir, capture_output=True, text=True,
                              timeout=60).stdout
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""
