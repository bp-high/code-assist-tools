"""jev CLI — check the key, run a quick judgment, route a prompt, or act as a hook.

    jev ping                                   # key present? list models
    jev ask --state "who calls FlushDB" --noul "Is this a call-graph question?"
    jev ask --state-file ticket.json --choice "Which team?" --options billing,technical,sales
    jev route "implement a Tile38 cleaner mirroring FlushDB"   # -> model tier
    jev guard   < hook.json                    # Claude Code PreToolUse hook (exit 2 = block)

Set TYPESAFE_API_KEY first (see jev/README.md)."""
from __future__ import annotations

import argparse
import json
import sys

from .agent import hook_main, route_model
from .client import API_KEY_ENV, Jev, JevError
from .questions import choice, noul, score


def _client() -> Jev:
    j = Jev.from_env()
    if j is None:
        print(f"jev: {API_KEY_ENV} is not set. Create a key at https://console.typesafe.ai/ "
              f"and `export {API_KEY_ENV}=...` (or copy .env.example).", file=sys.stderr)
        sys.exit(2)
    return j


def cmd_ping(args) -> int:
    j = _client()
    try:
        models = j.models()
    except Exception as e:
        print(f"jev: key present but /v1/models failed: {e}", file=sys.stderr)
        return 1
    print(f"ok  base={j.base_url} default_model={j.model}")
    for m in models:
        print(f"  {m.get('name'):<14} {m.get('release_date', ''):<12} {m.get('description', '')}")
    return 0


def cmd_ask(args) -> int:
    j = _client()
    if args.state_file:
        with open(args.state_file) as fh:
            raw = fh.read()
        try:
            state = json.loads(raw)
        except json.JSONDecodeError:
            state = raw
    else:
        state = args.state
    questions = {}
    for i, q in enumerate(args.noul or []):
        questions[f"noul_{i}"] = noul(q)
    for i, q in enumerate(args.choice or []):
        if not args.options:
            print("--choice needs --options a,b,c", file=sys.stderr); return 2
        questions[f"choice_{i}"] = choice(q, [o.strip() for o in args.options.split(",")])
    for i, q in enumerate(args.score or []):
        if not args.levels:
            print("--score needs --levels 'l0|l1|l2'", file=sys.stderr); return 2
        questions[f"score_{i}"] = score(q, [l.strip() for l in args.levels.split("|")])
    if not questions:
        print("give at least one of --noul/--choice/--score", file=sys.stderr); return 2
    try:
        a = j.ask(state, questions, model=args.model)
    except JevError as e:
        print(f"jev: {e}", file=sys.stderr); return 1
    out = {k: {kk: vv for kk, vv in v.__dict__.items() if vv not in (None, {}, [])} for k, v in a.items()}
    print(json.dumps({"model": a.model, "answers": out, "usage": a.usage}, indent=2))
    return 0


def cmd_route(args) -> int:
    r = route_model(" ".join(args.task), _client())
    print(json.dumps(r.__dict__, indent=2))
    return 0


def cmd_guard(args) -> int:
    return hook_main()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jev", description="Jev (TypeSafe System One) seam for code-assist-tools")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ping", help="check the API key and list models").set_defaults(func=cmd_ping)
    a = sub.add_parser("ask", help="one request: a state plus noul/choice/score questions")
    a.add_argument("--state", default="")
    a.add_argument("--state-file", default=None, help="text or JSON file to use as state")
    a.add_argument("--noul", action="append", help="yes/no question (repeatable)")
    a.add_argument("--choice", action="append", help="pick-one question (repeatable; needs --options)")
    a.add_argument("--options", default=None, help="comma-separated options for --choice")
    a.add_argument("--score", action="append", help="rating question (repeatable; needs --levels)")
    a.add_argument("--levels", default=None, help="'|'-separated ordered levels for --score")
    a.add_argument("--model", default=None)
    a.set_defaults(func=cmd_ask)
    r = sub.add_parser("route", help="pick a `claude --model` tier for a task prompt")
    r.add_argument("task", nargs="+")
    r.set_defaults(func=cmd_route)
    sub.add_parser("guard", help="PreToolUse hook: block destructive Bash (reads hook JSON on stdin)").set_defaults(func=cmd_guard)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
