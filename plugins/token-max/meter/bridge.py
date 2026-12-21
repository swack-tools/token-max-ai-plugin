#!/usr/bin/env python3
import os, sys, json, re, time, sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from prkit import __main__ as cli
import meter


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"


def measure(a, result, snapshots):
    import tiktoken, tiktoken.load

    os.environ["TIKTOKEN_CACHE_DIR"] = str(meter.B / "cache")

    def offline(*args, **kwargs):
        raise ValueError("offline")

    tiktoken.load.read_file = offline
    enc = tiktoken.get_encoding("o200k_base")

    def count(s):
        if len(s) > 1048576 or re.search(r"(.)\1{4095}", s):
            raise ValueError("oversized sample")
        return len(enc.encode_ordinary(s))

    op = a.op
    now = int(time.time())
    sent = count(encode(result))
    d = sqlite3.connect(meter.B / "counts.db", timeout=0.12)
    ref = None
    n = 1
    paged = False
    if op == "read":
        if "handle" not in result or result["bytes"] > 2**20:
            return
        h = result["handle"][1:]
        if not re.fullmatch("[0-9a-f]{64}", h):
            return
        ref = meter.key(
            (os.getenv("CODEX_THREAD_ID") or os.getenv("CLAUDE_CODE_SESSION_ID"), h)
        )
        if result["offset"]:
            row = d.execute(
                "select phase from pairs where ref=? and op='read' order by rowid desc limit 1",
                (ref,),
            ).fetchone()
            if not row:
                return
            op = "page"
            p = row[0]
            full = 0
        else:
            body = (cli.store.home() / "pages" / h).read_text()
            p = meter.phase(a.source + " " + body[:2048])
            full = count(re.sub(r"(?m)^\d+ ", "", body))
            paged = result["next"] is not None
    else:
        if not snapshots:
            return
        p = {"delta": "review", "watch": "CI", "turn": "merge"}.get(op, "PR")
        n = len(snapshots)
        by_version = {}
        full = 0
        for r in snapshots:
            version = r.get("version") or id(r)
            if version not in by_version:
                by_version[version] = count(encode(r["pr"]))
            full += by_version[version]
    with d:
        cursor = d.execute(
            "insert into pairs values(?,?,?,?,?,?,?,?)",
            (now, op, p, ref, full, sent, paged, n),
        )

        client = sid = None
        for name, var in [
            ("Claude", "CLAUDE_CODE_SESSION_ID"),
            ("Antigravity", "ANTIGRAVITY_CONVERSATION_ID"),
            ("Codex", "CODEX_THREAD_ID"),
            ("Codex", "CODEX_SESSION_ID"),
        ]:
            if os.getenv(var):
                client = name
                sid = meter.key((name, os.getenv(var)))
                break
        if not client:
            if os.getenv("CLAUDECODE"):
                client = "Claude"
            elif os.getenv("ANTIGRAVITY_AGENT"):
                client = "Antigravity"
        d.execute(
            "insert into attribution values(?,?,?,?)",
            (cursor.lastrowid, client, sid, meter.key(encode(result).strip())),
        )


def install():
    run = cli.run

    def tracked(a):
        if a.op not in ("read", "watch", "refresh", "turn", "delta", "show") or getattr(
            a, "section", None
        ):
            return run(a)
        snapshots = []
        attr = "record" if a.op in ("delta", "show") else "refresh"
        original = getattr(cli.store, attr)

        def capture(*args, **kwargs):
            r = original(*args, **kwargs)
            if len(snapshots) < 256:
                snapshots.append(r if attr == "record" else r[0])
            return r

        setattr(cli.store, attr, capture)
        try:
            result, status = run(a)
        finally:
            setattr(cli.store, attr, original)
        try:
            if len(snapshots) < 256 and (
                snapshots or (a.op == "read" and "handle" in result)
            ):
                measure(a, result, snapshots)
        except Exception:
            pass  # Measurement failures must not change PR Kit results.
        return result, status

    cli.run = tracked


if __name__ == "__main__":
    install()
    raise SystemExit(cli.main())
