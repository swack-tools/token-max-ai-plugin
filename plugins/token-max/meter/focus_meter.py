import os, re, sqlite3, time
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


def status():
    with closing(sqlite3.connect((meter.B/"counts.db").as_uri()+"?mode=ro",uri=True)) as d:
        since = int(time.time())-3600
        lines = ["Past hour across local sessions"]
        for a,i,c,big,n,vol,switch,gap in d.execute("""
          select client,sum(i),sum(c),sum(i>=100000),count(loss.id),sum(case when loss.id is not null then i else 0 end),
          sum(coalesce(changed,0)),sum(coalesce(idle,0))
          from usage left join loss using(id) where t>? group by client""",(since,)):
            lines.append(f"{a} · {i-c:,} fresh · {c/max(i,1):.1%} cached · {big} inputs ≥100k · {n} cache drops ({vol:,} tokens, {switch} model changes, {gap} long gaps)")
            if big:
                lines.append("Batch related work. Use a brief handoff at the next task boundary.")
            if n:
                lines.append("Check model changes, idle periods and unstable prefixes before adjusting cache settings.")
        return "\n".join(lines)
