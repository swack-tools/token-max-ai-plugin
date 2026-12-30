import json, os, re, sqlite3, time
from contextlib import closing
import meter


def identity():
    for name, var in [("Claude","CLAUDE_CODE_SESSION_ID"),
                      ("Antigravity","ANTIGRAVITY_CONVERSATION_ID"),
                      ("Codex","CODEX_THREAD_ID"),("Codex","CODEX_SESSION_ID")]:
        if os.getenv(var):
            return name, meter.key((name,os.environ[var]))
    if os.getenv("CLAUDECODE"):
        return "Claude", None
    if os.getenv("ANTIGRAVITY_AGENT"):
        return "Antigravity", None
    return None, None


def record(op, full, payload):
    if re.search(r"(.)\1{4095}", full):
        return
    import tiktoken, tiktoken.load
    os.environ["TIKTOKEN_CACHE_DIR"] = str(meter.B / "cache")
    def offline(*args, **kwargs):
        raise ValueError("offline only")
    tiktoken.load.read_file = offline
    enc = tiktoken.get_encoding("o200k_base")
    client,sid = identity()
    ref = meter.key((sid or client, meter.key(full)))
    sent = len(enc.encode_ordinary(payload+"\n"))
    op = "focus-"+op
    with closing(sqlite3.connect((meter.B/"counts.db").as_uri()+"?mode=rw",uri=True,timeout=.15)) as d:
        now = int(time.time())
        sql = "select 1 from pairs where ref=? and t>=? and op like 'focus-%' and full>0 limit 1"
        args = (ref,now-900)
        baseline = 0 if d.execute(sql,args).fetchone() else len(enc.encode_ordinary(full))
        with d:
            d.execute("begin immediate")
            if d.execute(sql,args).fetchone():
                baseline = 0
            row = d.execute("insert into pairs values(?,?, 'other',?,?,?,?,1)",
                            (now,op,ref,baseline,sent,int(not baseline)))
            d.execute("insert into attribution values(?,?,?,?)",
                      (row.lastrowid,client,sid,meter.key(payload)))


def checkpoint_hint():
    """Claim a single advisory for this thread and window. Never start a job."""
    client, sid = identity()
    if client != "Codex" or not sid:
        return None
    try:
        with closing(sqlite3.connect((meter.B/"counts.db").as_uri()+"?mode=rw",
                                     uri=True,timeout=.15)) as d, d:
            row = d.execute("select data,notified from focus_health where sid=?", (sid,)).fetchone()
            if not row:
                return None
            state = json.loads(row[0])
            window = state.get("window", "initial")
            stamp, tokens = state.get("current", (0, 0))
            if row[1] == window or not 0 <= time.time()-stamp < 300:
                return None
            signals = meter._focus_module()
            flags = signals.pressure(state, time.time(), signals.configured_limit())["alerts"]
            if tokens < 100000 and not flags:
                return None
            claimed = d.execute("""update focus_health set notified=?
                where sid=? and data=? and notified is ?""", (window, sid, row[0], row[1])).rowcount
        if claimed:
            if flags:
                return ("Input ≥100k. " if tokens >= 100000 else "") + ", ".join(flags) + ". At a safe boundary checkpoint and assess handoff. Keep all checks and reviews."
            return "Input ≥100k. At the next safe boundary use tm-focus checkpoint with revision, evidence and next unread spans. Keep all checks and reviews."
    except (sqlite3.Error, ValueError, TypeError, AttributeError, OSError):
        return None
    return None


def recovery_status(d, now):
    client, sid = identity()
    if client != "Codex" or not sid:
        return []
    try:
        row = d.execute("select data from focus_health where sid=? and t>?", (sid, now-3600)).fetchone()
        if not row:
            return []
        signals = meter._focus_module()
        state = json.loads(row[0])
        detail = signals.recovery(state, now)
        stats = signals.pressure(state, now, signals.configured_limit())
        repeated = signals.summarize(state, now)[1]
        truncated = detail["truncated"]
        measured = detail.get("truncated_measured", 0)
        marker_note = (f"{detail['truncated_repeated']:,} in truncated results ({measured}/{truncated} measured)"
                       if measured else f"{truncated} truncation markers")
        return [
            "This Codex thread · past hour · overlapping diagnostics, do not sum",
            *([", ".join(stats["alerts"])] if stats["alerts"] else []),
            "Retained {retained:,} · recovery {recovery_input:,} of {fresh_input:,} measured fresh input · "
            "images {images} ({duplicate_images} repeats)".format(**stats),
            "Summaries {summaries}/{resets} matched · {summary_input:,} fresh · {summary_output:,} output".format(**detail),
            "After reset · first {first:,} fresh ({first_count}) · second {second:,} fresh ({second_count})".format(**detail),
            f"Repeated characters {repeated:,} · " +
            "{cross:,} across reset ({early:,} within 5 min, {later:,} later) · ".format(
                later=detail["cross"]-detail["early"], **detail) + marker_note,
        ]
    except (sqlite3.Error, ValueError, TypeError, AttributeError, OSError, ImportError, KeyError):
        return []


def status():
    with closing(sqlite3.connect((meter.B/"counts.db").as_uri()+"?mode=ro",uri=True)) as d:
        since = int(time.time())-3600
        lines = ["Past hour across local sessions"]
        for a,i,c,big,n,vol,switch,gap in d.execute("""
          select client,sum(i),sum(c),sum(i>=100000),count(loss.id),sum(case when loss.id is not null then i else 0 end),
          sum(coalesce(changed,0)),sum(coalesce(idle,0))
          from usage left join loss using(id) where t>? group by client""",(since,)):
            lines.append(f"{a} · {i-c:,} fresh · {c/max(i,1):.1%} cached · {big} inputs ≥100k · {n} cache drops ({vol:,} tokens, {switch} model changes, {gap} long gaps)")
            if n:
                lines.append("Check model changes, idle periods and unstable prefixes before adjusting cache settings.")
        lines.extend(recovery_status(d, since + 3600))
        return "\n".join(lines)
