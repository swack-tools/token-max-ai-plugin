#!/usr/bin/env python3
import argparse, datetime, fcntl, hashlib, json, os, re, sqlite3, time
from pathlib import Path
from contextlib import closing
from wire import fields

os.umask(0o077)
B = Path(__file__).resolve().parent
H = Path.home()


def key(s):
    return hashlib.sha256(str(s).encode()).digest()[:16]


def connect():
    d = sqlite3.connect(B / "counts.db", timeout=2)
    d.executescript("""pragma journal_mode=WAL;
 create table if not exists loss(id blob primary key,changed integer,idle integer);
 create table if not exists usage(id blob primary key,t integer,client text,phase text,i integer,c integer,o integer);
 create index if not exists times on usage(t);
 create table if not exists state(id blob primary key,data text);
 create table if not exists pairs(t integer,op text,phase text,ref blob,full integer,sent integer,paged integer,n integer);
 create table if not exists cumulative(id integer primary key,tokens integer);
 insert or ignore into cumulative select 1,coalesce(sum(i+o),0) from usage where not exists(select 1 from cumulative);
 create trigger if not exists tally after insert on usage begin update cumulative set tokens=tokens+new.i+new.o; end;
 create trigger if not exists adjust after update on usage begin update cumulative set tokens=tokens+new.i+new.o-old.i-old.o; end;
 create table if not exists models(id blob primary key,model text);
 create table if not exists contexts(sid blob,t integer,model text,primary key(sid,t));
 create table if not exists attribution(pair integer primary key,client text,sid blob,digest blob);
 create index if not exists pairtime on pairs(t);
 create index if not exists hashes on attribution(digest);
 create table if not exists heartbeat(last integer);
 create index if not exists handles on pairs(ref,t);
 """)
    return d


def get(d, k):
    r = d.execute("select data from state where id=?", (key(k),)).fetchone()
    return json.loads(r[0]) if r else {}


def put(d, k, v):
    d.execute("insert or replace into state values(?,?)", (key(k), json.dumps(v)))


patterns = [
    (p, re.compile(r, re.I))
    for p, r in [
        (
            "merge",
            r"\bgh pr merge\b|merge_pull_request|/merge\b|\bgit (merge|rebase|pull)\b|prkit (turn|release)\b",
        ),
        (
            "review",
            r"@codex\b|codex-connector|reviewthreads|pull_request_review|reviewcomments|/reviews\b|request[_ -]review|prkit delta|codex review",
        ),
        (
            "CI",
            r"\bgh (run|pr checks|workflow)\b|check[-_]runs|statuscheckrollup|prkit watch|actions/runs",
        ),
        ("PR", r"\bgh pr\b|pull_request|prkit (show|refresh|reserve)|/pulls/"),
    ]
]


def phase(s):
    if "<<" in s:
        s = s.split("<<", 1)[0]

    return next((p for p, r in patterns if r.search(s[:24000])), "other")


def model_name(value):
    return (
        value
        if isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9._:/+-]{1,100}", value)
        and value != "<synthetic>"
        else None
    )


def context(d, sid, t, model):
    if model_name(model):
        d.execute("insert or replace into contexts values(?,?,?)", (sid, t, model))


def identify(d, result, t, a, sid):
    if isinstance(result, list):
        for item in result:
            if isinstance(item, dict):
                identify(d, item.get("text"), t, a, sid)
        return
    if not isinstance(result, str) or len(result) > 100000:
        return
    for line in result.splitlines():
        line = line.strip()
        if len(line) < 15 or not line.startswith("{") or not line.endswith("}"):
            continue
        matches = d.execute(
            """select pair from attribution join pairs on pairs.rowid=pair
                 where digest=? and pairs.t between ? and ? and (client is null or client=?) and sid is null limit 2""",
            (key(line), t - 180, t + 3, a),
        ).fetchall()
        if len(matches) == 1:
            d.execute(
                "update attribution set client=?, sid=? where pair=?",
                (a, sid, matches[0][0]),
            )


def event(d, id, t, a, p, i, c, o, model=None, state=None):
    if not (0 <= c <= i and o >= 0 and i + o):
        return
    if state is not None:
        ident = key((a, id))
        prev = state.get("last_request")
        current = [ident.hex(), t, model_name(model), c]
        if prev and prev[0] != current[0] and prev[3] and c == 0 and i >= 20000 and t >= prev[1]:
            changed = int(bool(prev[2] and current[2] and prev[2] != current[2]))
            idle = int(a != "Antigravity" and t-prev[1] >= 900)
            d.execute("insert or ignore into loss values(?,?,?)",(ident,changed,idle))
        if c and prev and prev[0] == current[0] and not prev[3]:
            d.execute("delete from loss where id=?", (ident,))
        state["last_request"] = current
    if model_name(model):
        d.execute("insert or replace into models values(?,?)", (key((a, id)), model))
    d.execute(
        """insert into usage values(?,?,?,?,?,?,?) on conflict(id) do update set
 i=max(i,excluded.i),o=max(o,excluded.o),c=max(c,excluded.c),
 phase=case when phase='other' then excluded.phase else phase end""",
        (key((a, id)), t, a, p, i, c, o),
    )


def logs(d, path, a, s, start):
    sid = key((a, path.stem[-36:]))
    with path.open("rb") as f:
        if s.get("pos", 0) > os.fstat(f.fileno()).st_size:
            s.clear()
        f.seek(s.get("pos", 0))
        while line := f.readline():
            if not line.endswith(b"\n"):
                break
            s["pos"] = f.tell()
            if a == "Codex" and not (
                b"token_count" in line
                or b"token_usage_record" in line
                or b'"turn_context"' in line
                or b'tool_call_output"' in line
                or b'"function_call_output"' in line
                or b'tool_call"' in line
                or b'function_call"' in line
            ):
                continue
            if (
                a == "Claude"
                and b'"usage"' not in line
                and b'"tool_result"' not in line
            ):
                continue
            try:
                row = json.loads(line)
                ts = row["timestamp"]
                t = int(datetime.datetime.fromisoformat(ts).timestamp())
                if a == "Codex":
                    x = row.get("payload") or {}
                    if row.get("type") == "turn_context":
                        s["model"] = model_name(x.get("model"))
                        context(d, sid, t, s["model"])
                        continue
                    if x.get("type") in ("function_call_output","custom_tool_call_output"):
                        if t >= start:
                            identify(d, x.get("output"), t, a, sid)
                        continue
                    if x.get("type") in ("function_call", "custom_tool_call"):
                        p = phase(
                            str(x.get("name"))
                            + " "
                            + str(x.get("arguments", x.get("input", "")))
                        )
                        if p != "other":
                            s["phase"] = [p, t]
                        continue
                    # Both formats describe the same cumulative thread counters.
                    if row.get("type") == "token_usage_record":
                        u = x.get("thread_token_usage")
                        last = x.get("usage")
                    elif x.get("type") == "token_count":
                        info = x.get("info") or {}
                        u = info.get("total_token_usage")
                        last = info.get("last_token_usage")
                    else:
                        continue
                    if not u:
                        continue
                    names = ["input_tokens", "cached_input_tokens", "output_tokens"]
                    cur = [u.get(k, 0) for k in names]
                    if any(type(v) is not int or v < 0 for v in cur) or cur[1] > cur[0]:
                        continue
                    prev = s.get("prev")
                    s["prev"] = cur
                    if prev == cur:
                        continue
                    if prev is None or any(x < y for x, y in zip(cur, prev)):
                        delta = [
                            (last or u).get(k, 0) for k in names
                        ]
                    else:
                        delta = [x - y for x, y in zip(cur, prev)]
                    p, pt = s.pop("phase", ["other", 0])
                    if t >= start:
                        event(
                            d,
                            (ts, cur),
                            t,
                            a,
                            p if abs(t - pt) < 180 else "other",
                            *delta,
                            model=s.get("model"), state=s,
                        )
                elif t >= start and row.get("type") == "user":
                    for v in row.get("message", {}).get("content", []):
                        if isinstance(v, dict) and v.get("type") == "tool_result":
                            identify(d, v.get("content"), t, a, sid)
                elif t >= start and row.get("type") == "assistant":
                    x = row["message"]
                    u = x.get("usage") or {}
                    if not x.get("id") or x["id"] == "<synthetic>":
                        continue
                    p = phase(
                        str(
                            [
                                v
                                for v in x.get("content", [])
                                if isinstance(v, dict) and v.get("type") == "tool_use"
                            ]
                        )
                    )
                    context(d, sid, t, x.get("model"))
                    c = u.get("cache_read_input_tokens", 0)
                    event(
                        d,
                        x["id"],
                        t,
                        a,
                        p,
                        u.get("input_tokens", 0)
                        + c
                        + u.get("cache_creation_input_tokens", 0),
                        c,
                        u.get("output_tokens", 0),
                        model=x.get("model"), state=s,
                    )
            except (ValueError, KeyError, TypeError, AttributeError):
                s["bad"] = s.get("bad", 0) + 1


def ag(d, path, s, start, now):
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)
    ) as db:
        if "idx" not in s and path.stat().st_birthtime < start:
            s["idx"] = db.execute(
                "select coalesce(max(idx),-1) from gen_metadata"
            ).fetchone()[0]
            return
        sid = key(("Antigravity", path.stem))
        # A terminal may not inherit a conversation ID. Match only recent,
        # uniquely identifiable PR Kit replies in the tail of active sessions.
        if d.execute(
            "select 1 from pairs p join attribution a on a.pair=p.rowid where p.t>=? and a.sid is null and (client is null or client='Antigravity') limit 1",
            (now - 180,),
        ).fetchone():
            try:
                for (b,) in db.execute(
                    "select step_payload from steps where idx>(select max(idx)-32 from steps) and step_type=132"
                ):
                    try:
                        for field in (140, 2, 3):
                            b = dict(fields(b))[field]
                        info = dict(fields(b))
                        if info.get(6) == b"terminal":
                            reply = dict(fields(dict(fields(info[10]))[3])).get(4, b"")
                            identify(
                                d,
                                reply.decode(errors="ignore"),
                                now,
                                "Antigravity",
                                sid,
                            )
                    except (
                        KeyError,
                        IndexError,
                        ValueError,
                        AttributeError,
                        TypeError,
                    ):
                        continue
            except sqlite3.OperationalError:
                pass  # Tool attribution is optional when the steps table is unavailable.
        for idx, b in db.execute(
            "select idx,data from gen_metadata where idx>? order by idx",
            (s.get("idx", -1),),
        ):
            s["idx"] = idx
            try:
                meta = dict(fields(dict(fields(b))[1]))
                u = dict(fields(meta[4]))
                model = f"Model {u[1]}" if isinstance(u.get(1), int) else None
                if model:
                    model = model.replace(" ", "-")
                context(d, sid, now, model)
                c = u.get(5, 0)
                ident = u.get(12) or u.get(11) or u.get(7) or (path.stem, idx)
                event(
                    d,
                    ident,
                    now,
                    "Antigravity",
                    phase(meta.get(9, b"")[:24000].decode(errors="ignore")),
                    u.get(2, 0) + u.get(4, 0) + c,
                    c,
                    u.get(3, 0),
                    model=model, state=s,
                )
            except (ValueError, IndexError, TypeError, KeyError, AttributeError):
                s["bad"] = s.get("bad", 0) + 1


def files():
    for a, roots in [
        ("Codex", [H / ".codex/sessions"]),
        ("Claude", [H / ".claude/projects", H / ".claude-metered/projects"]),
        ("Antigravity", list(H.glob(".gemini/antigravity*/conversations"))),
    ]:
        for root in roots:
            for parent, dirs, names in os.walk(root):
                dirs[:] = [p for p in dirs if p not in ("tool-results", ".git")]
                suffix = ".db" if a == "Antigravity" else ".jsonl"
                for name in names:
                    if name.endswith(suffix):
                        path = Path(parent) / name
                        if not path.is_symlink():
                            yield a, path


def scan(d, now):
    m = get(d, "settings") or dict(
        start=now,
        until=now - 900,
        last=now - 900,
    )
    errors = 0
    retry = []
    for a, path in files():
        try:
            st = path.stat()
            mt = st.st_mtime_ns
            if a == "Antigravity":
                try:
                    mt = max(mt, os.stat(str(path) + "-wal").st_mtime_ns)
                except FileNotFoundError:
                    pass  # A database may have no active WAL.
            if (
                mt < (m["last"] - 3) * 10**9
                and not (a == "Antigravity" and "seed" not in m)
                and (not m.get("retry") or key(path).hex() not in m["retry"])
            ):
                continue
            k = (a, st.st_dev, st.st_ino, path.name)
            s = get(d, k)
            if s.get("mt") == mt:
                continue
            with d:
                if a == "Antigravity":
                    ag(d, path, s, m["start"], now)
                else:
                    logs(d, path, a, s, m["until"])
                s["mt"] = mt
                put(d, k, s)
        except FileNotFoundError:
            pass  # A session file can disappear during rotation.
        except (sqlite3.Error, OSError):
            errors += 1
            retry.append(key(path).hex())
    m.update(last=now, seed=True, errors=errors, retry=retry)
    with d:
        put(d, "settings", m)
        d.execute(
            "insert or replace into heartbeat(rowid,last) values(1,?)", (m["last"],)
        )
    return m


def totals(d, since):
    return d.execute(
        "select total(i),total(c),total(o) from usage where t>=?", (since,)
    ).fetchone()


def summary(d, now, mins):
    since = now - mins * 60 if mins else 0
    i, c, o = map(int, totals(d, since))
    return f"{str(mins) + 'm' if mins else 'Tracked'} · {i + o:,} tokens · {i:,} in ({c:,} cached) · {o:,} out"


def report(d, now, mins):
    m = get(d, "settings")
    print(summary(d, now, mins))
    since = now - mins * 60 if mins else 0
    for col in ("client", "phase"):
        rows = {
            p: (i, c, o)
            for p, i, c, o in d.execute(
                f"select {col},sum(i),sum(c),sum(o) from usage where t>=? group by 1",
                (since,),
            )
        }
        for p in (
            ["Codex", "Claude", "Antigravity"]
            if col == "client"
            else ["review", "CI", "merge", "PR"]
        ):
            i, c, o = rows.get(p, (0, 0, 0))
            if col == "client" or i + o:
                print(f"  {p:13} {i:,} in · {c:,} cached · {o:,} out")
    print("Tool comparisons · full → emitted · signed reduction (o200k)")
    rows = d.execute(
        "select phase,op,sum(n),sum(full),sum(sent) from pairs where t>=? group by 1,2",
        (since,),
    ).fetchall()
    if not rows:
        print("  No samples in this window.")
    else:
        full = sum(row[3] for row in rows)
        sent = sum(row[4] for row in rows)
        print(f"  Total · {full:,} → {sent:,} · {full - sent:+,}")
    for p, k, n, f, s in rows:
        print(f"  {p}/{k} ×{n} · {f:,} → {s:,} · {f - s:+,}")
    first, n = d.execute(
        """select sum(not exists(select 1 from pairs b where b.ref=a.ref and b.op='page' and b.rowid>a.rowid and b.t<a.t+900)),count(*)
 from pairs a where a.op='read' and paged and full>=3000 and t between ? and ?""",
        (max(0, since - 900), now - 900),
    ).fetchone()
    if n:
        print(
            f"  Completed 15m windows without a follow-up · {first}/{n} eligible reads ({first / n:.1%})"
        )
    print(
        "Phase tags are approximate. Output reductions exclude client overhead and are not billing savings."
    )
    if m:
        print(
            "Last scan",
            datetime.datetime.fromtimestamp(m["last"]).isoformat(),
            "· file errors",
            m["errors"],
        )


def main():
    p = argparse.ArgumentParser()
    g = p.add_mutually_exclusive_group()
    for a in ("tick", "all"):
        g.add_argument("--" + a, action="store_true")
    g.add_argument("--minutes", type=int, default=15)
    args = p.parse_args()
    if args.minutes <= 0:
        p.error("minutes must be positive")
    d = connect()
    now = int(time.time())
    if args.tick:
        with (B / "lock").open("a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            scan(d, now)
    if not args.tick:
        report(d, now, 0 if args.all else args.minutes)


if __name__ == "__main__":
    main()
