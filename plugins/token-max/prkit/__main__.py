import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from . import compact, github, store


def version():
    plugin = Path(__file__).resolve().parents[1]
    for relative in ("plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
        manifest = plugin / relative
        if manifest.is_file():
            return json.loads(manifest.read_text(encoding="utf-8"))["version"]
    return "unknown"


def parser():
    banner = f"prkit {version()} (Token Max) · Made by swack-tools"
    p = argparse.ArgumentParser(
        prog="prkit",
        usage="%(prog)s [-h] [-V] COMMAND ...",
        description=f"{banner}\nRead log excerpts and coordinate GitHub pull requests across sessions.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples:
  prkit read build.log --match 'error'
  prkit refresh owner/repo 42
  prkit show owner/repo 42 --section checks

File excerpts and PR data persist locally. Avoid reading secrets.
Use prkit COMMAND --help for options, man prkit for details or tldr prkit for examples.
https://github.com/swack-tools/token-max-ai-plugin""",
    )
    p.add_argument("-V", "--version", action="version", version=banner)
    subs = p.add_subparsers(dest="op", required=True)
    board = subs.add_parser(
        "board", help="list locally observed open PRs and held turns"
    )
    board.add_argument("repo")
    board.add_argument("--offset", type=int, default=0)
    read = subs.add_parser("read", help="numbered text or @handle")
    read.add_argument("source")
    for name, default in [("offset", 0), ("limit", 6000), ("start", 1), ("end", 0)]:
        read.add_argument("--" + name, type=int, default=default)
    read.add_argument("--match")
    read.add_argument("--known", help="previous handle without @")
    for action, helptext in {
        "refresh": "read live GitHub evidence",
        "show": "read local state",
        "watch": "poll until change or deadline",
        "claim": "record the PR opener",
        "handoff": "save a note or transfer ownership",
        "delta": "inspect reviewer activity",
        "cancel-reservation": "clear a confirmed unsent local request",
        "reserve": "deduplicate a manual review request locally",
        "turn": "take a local integration turn",
        "release": "release the local turn",
    }.items():
        cmd = subs.add_parser(action, help=helptext)
        cmd.add_argument("repo", help="[host/]owner/repo")
        cmd.add_argument("pr", type=int)
        if action not in ("refresh", "show", "delta"):
            cmd.add_argument("--actor", required=True)
        if action in (
            "handoff",
            "cancel-reservation",
            "reserve",
            "turn",
            "release",
            "watch",
        ):
            cmd.add_argument("--version", required=True)
        if action == "show":
            cmd.add_argument(
                "--section",
                choices=[
                    "reviews",
                    "reactions",
                    "reviewRequests",
                    "threads",
                    "comments",
                    "checks",
                    "requests",
                    "turn",
                    "handoff",
                ],
            )
            cmd.add_argument("--offset", type=int, default=0)
        if action == "watch":
            cmd.add_argument("--seconds", type=int, default=300)
        if action in ("delta", "reserve", "cancel-reservation"):
            cmd.add_argument("--reviewer", default="codex")
        if action in ("reserve", "cancel-reservation"):
            cmd.add_argument("--scope", default="full")
        if action == "cancel-reservation":
            cmd.add_argument("--confirmed-unsent", action="store_true", required=True)
        if action == "reserve":
            cmd.add_argument(
                "--reconciled",
                action="store_true",
                help="verified older mentions do not cover this head",
            )
        if action == "handoff":
            cmd.add_argument("--to", required=True)
            cmd.add_argument("--note", required=True)
        if action == "turn":
            cmd.add_argument("--target", required=True)
            cmd.add_argument(
                "--proof", required=True, help="owner-verified current review reference"
            )
            cmd.add_argument("--check", action="append", dest="checks", default=[])
    return p


def run(a):
    if a.op == "board":
        return store.board(a.repo, a.offset), 0
    if a.op == "read":
        return compact.read(
            a.source, a.offset, a.limit, a.match, a.start, a.end, a.known
        ), 0
    k = store.key(a.repo, a.pr)
    if a.op == "refresh":
        r, changed = store.refresh(k)
        return dict(store.summary(r), changed=changed), 0
    if a.op == "watch":
        if a.seconds < 1:
            raise ValueError("positive watch window required")
        return store.watch(k, a.actor, a.seconds, a.version)
    if a.op in ("show", "delta"):
        with store.transaction() as db:
            r = store.record(db, k)
        if a.op == "delta":
            return dict(
                github.delta(r["pr"], a.reviewer),
                version=r["version"],
                head=r["pr"]["headRefOid"],
            ), 0
        if not a.section:
            return dict(
                store.summary(r), turn=r.get("turn"), watcher=store.active_watcher(k, r)
            ), 0
        v = r["pr"].get(a.section, r.get(a.section))
        if isinstance(v, list):
            return {"total": len(v), "items": v[a.offset : a.offset + 10]}, 0
        return v, 0
    if a.op in ("reserve", "turn", "cancel-reservation"):
        store.refresh(k)
    opts = vars(a).copy()
    for x in ("op", "actor", "repo", "pr"):
        opts.pop(x)
    r = store.edit(k, a.actor, a.op, **opts)
    if a.op == "turn":
        return r["turn"], 0
    if a.op == "reserve":
        return r["requests"][-1], 0
    return store.summary(r), 0


def main():
    os.umask(0o077)
    try:
        result, status = run(parser().parse_args())
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return status
    except (
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        OSError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        print("prkit:", exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
