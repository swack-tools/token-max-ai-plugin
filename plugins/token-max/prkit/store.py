"""Local coordination for cooperating processes sharing one private directory."""

import fcntl
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from . import github


def home():
    p = Path(
        os.environ.get("PRKIT_HOME", Path.home() / ".local/state/prkit")
    ).expanduser()
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    if p.is_symlink() or p.stat().st_uid != os.getuid() or p.stat().st_mode & 0o077:
        raise ValueError("use a private PRKIT_HOME directory (0700)")
    return p


def key(repo, num):
    repo = repo.lower()
    if repo.count("/") == 1:
        repo = "github.com/" + repo
    if (
        not re.fullmatch(r"[a-z0-9][a-z0-9.-]*/[a-z0-9][a-z0-9_.-]*/[a-z0-9_.-]+", repo)
        or num <= 0
    ):
        raise ValueError("expected [host/]owner/repository and positive PR number")
    return f"{repo}/{num}"


def digest(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()


@contextmanager
def lock(label):
    with (home() / digest(label)).open("a") as fp:
        try:
            fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("observer already active; use show")
        yield


@contextmanager
def transaction():
    db = sqlite3.connect(home() / "ledger.db", isolation_level=None)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, data TEXT NOT NULL)"
        )
        yield db
        db.commit()
    finally:
        db.close()


def get(db, key):
    row = db.execute("SELECT data FROM records WHERE id=?", (key,)).fetchone()
    return json.loads(row[0]) if row else {}


def put(db, key, data):
    db.execute("INSERT OR REPLACE INTO records VALUES (?,?)", (key, json.dumps(data)))


def record(db, k):
    r = get(db, k)
    if not r:
        raise ValueError("run refresh first")
    return r


def active_watcher(k, r):
    if r.get("watcher"):
        try:
            with lock("watch:" + k):
                return None
        except ValueError:
            return r["watcher"]
    return None


def summary(r):
    p = r["pr"]
    d = github.delta(p)
    return {
        "version": r["version"],
        "observed": r["observed"],
        "head": p["headRefOid"],
        "base": p["baseRefOid"],
        "target": p["baseRefName"],
        "state": p["state"],
        "draft": p["isDraft"],
        "merge": p["mergeStateStatus"],
        "decision": p["reviewDecision"],
        "ci": github.ci(p),
        "codex": [x["state"] for x in d["current"]],
        "threads": len(p["threads"]),
        "pending": len(d["pending"]),
        "reactions": len(d["reactions"]),
        "comments": len(p["comments"]),
        "owner": r.get("owner"),
        "watcher": r.get("watcher"),
        "handoff": r.get("handoff"),
        "merged": (p["mergeCommit"] or {}).get("oid"),
    }


def refresh(k, deadline=None):
    with lock("fetch:" + k):
        pr = github.fetch(k, deadline)
        with transaction() as db:
            r = get(db, k)
            prev = r.get("pr", {})
            changed = [x for x in pr if prev.get(x) != pr[x]]
            r.update(pr=pr, observed=int(time.time()), version=digest(pr))
            put(db, k, r)
            return r, changed


def require(r, version, actor):
    if r.get("owner") != actor:
        raise ValueError("only the recorded owner can do this")
    if r["version"] != version:
        raise ValueError("evidence changed; inspect refreshed state")


def lane(k, target):
    return "turn:" + k.rsplit("/", 1)[0] + "/" + target


def edit(k, actor, action, **args):
    if not actor.strip():
        raise ValueError("choose a unique session ID")
    with transaction() as db:
        r = record(db, k)
        p = r["pr"]
        if action == "claim":
            if r.get("owner", actor) != actor:
                raise ValueError("owned by " + r["owner"])
            r["owner"] = actor
        else:
            require(r, args["version"], actor)
            if action == "handoff":
                if r.get("turn"):
                    raise ValueError("release integration turn before transfer")
                if not args["to"].strip():
                    raise ValueError("missing recipient")
                r["handoff"] = {
                    "sender": actor,
                    "recipient": args["to"],
                    "note": args["note"],
                    "version": r["version"],
                    "head": p["headRefOid"],
                    "base": p["baseRefOid"],
                }
                r["owner"] = args["to"]
            elif action in ("reserve", "cancel-reservation"):
                if p["state"] != "OPEN" or p["isDraft"]:
                    raise ValueError("requires open non-draft PR")
                name = args["reviewer"].lower().removesuffix("[bot]")
                if name == "chatgpt-codex-connector":
                    name = "codex"
                d = github.delta(p, name)
                slot = "request:" + digest([k, p["headRefOid"], name, args["scope"]])
                if action == "cancel-reservation":
                    item = get(db, slot)
                    if (
                        not item
                        or not args.get("confirmed_unsent")
                        or item["actor"] != actor
                    ):
                        raise ValueError(
                            "original actor must confirm an unsent reservation"
                        )
                    for old in reversed(r["requests"]):
                        if old == item:
                            old["cancelled"] = int(time.time())
                            break
                    put(db, slot, {})
                    put(db, k, r)
                    return r
                if d["current"] or d["pending"]:
                    raise ValueError("current review exists; inspect delta")
                if (
                    d["mentions"] or d["commentsByReviewer"] or d["reactions"]
                ) and not args.get("reconciled"):
                    raise ValueError("verify prior comments and pending requests first")
                if get(db, slot):
                    raise ValueError("already reserved; reconcile before retry")
                item = {
                    "actor": actor,
                    "head": p["headRefOid"],
                    "reviewer": name,
                    "scope": args["scope"],
                    "at": int(time.time()),
                }
                put(db, slot, item)
                r.setdefault("requests", []).append(item)
            elif action == "turn":
                if r.get("turn"):
                    raise ValueError("already holding a turn")
                if p["baseRefName"] != args["target"]:
                    raise ValueError("unexpected target")
                ci = github.ci(p, args["checks"])
                if not ci["required"] or ci["missing"] or ci["blocking"]:
                    raise ValueError("missing or unsuccessful checks")
                if (
                    p["state"] != "OPEN"
                    or p["isDraft"]
                    or p["threads"]
                    or p["mergeable"] != "MERGEABLE"
                    or p["mergeStateStatus"] not in ("CLEAN", "HAS_HOOKS")
                    or p["reviewDecision"] not in (None, "APPROVED")
                ):
                    raise ValueError("integration blocked; inspect show")
                if not args["proof"].strip():
                    raise ValueError("supply verified review evidence")
                target = lane(k, args["target"])
                other = get(db, target)
                if other:
                    raise ValueError(
                        "turn held by " + other["actor"] + " on " + other["pr"]
                    )
                item = {
                    "pr": k,
                    "actor": actor,
                    "version": r["version"],
                    "target": args["target"],
                    "head": p["headRefOid"],
                    "base": p["baseRefOid"],
                    "proof": args["proof"],
                    "at": int(time.time()),
                }
                put(db, target, item)
                r["turn"] = item
            elif action == "release":
                item = r.get("turn")
                if not item:
                    raise ValueError("no turn")
                target = lane(k, item["target"])
                if get(db, target) != item:
                    raise ValueError("turn mismatch")
                put(db, target, {})
                del r["turn"]
            else:
                raise ValueError("unknown action")
        put(db, k, r)
        return r


def watch(k, actor, seconds, previous):
    with lock("watch:" + k):
        end = time.monotonic() + seconds
        delay = 5
        try:
            while True:
                try:
                    r, changed = refresh(k, end)
                except TimeoutError:
                    return {"timeout": previous, "incomplete": True}, 124
                with transaction() as db:
                    r = record(db, k)
                    r["watcher"] = actor
                    put(db, k, r)
                if previous != r["version"] or r["pr"]["state"] != "OPEN":
                    return dict(summary(r), changed=changed, watcher=None), 0
                left = end - time.monotonic()
                if left <= 0:
                    return {"unchanged": previous}, 124
                time.sleep(min(delay, left))
                delay = min(60, delay * 2)
                if time.monotonic() >= end:
                    return {"unchanged": previous}, 124
        finally:
            with transaction() as db:
                r = get(db, k)
                if r:
                    r.pop("watcher", None)
                    put(db, k, r)


def board(repo, offset=0):
    prefix = key(repo, 1).rsplit("/", 1)[0] + "/"
    if offset < 0:
        raise ValueError("negative offset")
    with transaction() as db:
        records = [
            (k, json.loads(data))
            for k, data in db.execute(
                "SELECT id, data FROM records WHERE id GLOB ? ORDER BY id",
                (prefix + "*",),
            )
        ]
    active = [(k, r) for k, r in records if r["pr"]["state"] == "OPEN" or r.get("turn")]
    rows = []
    for k, r in active[offset : offset + 10]:
        p = r["pr"]
        ci = github.ci(p)
        rows.append(
            {
                "pr": int(k.rsplit("/", 1)[1]),
                "state": p["state"],
                "owner": r.get("owner"),
                "watcher": active_watcher(k, r),
                "turn": (r.get("turn") or {}).get("target"),
                "target": p["baseRefName"],
                "head": p["headRefOid"][:12],
                "base": p["baseRefOid"][:12],
                "required": ci["required"],
                "blocking": len(ci["blocking"]),
                "threads": len(p["threads"]),
                "observed": r["observed"],
            }
        )
    return {"total": len(active), "items": rows}
