import tempfile,subprocess,time,sqlite3
from pathlib import Path
base=Path(__file__).resolve().parent
def check(expected, session=None):
    d.commit()
    output=subprocess.check_output([base/'TokenMax','--check',p],text=True)
    print(output.strip())
    assert output.startswith(expected)
    if session: assert output.strip().endswith(session)
with tempfile.TemporaryDirectory() as tmp:
    p=Path(tmp)/'test.db'
    d=sqlite3.connect(p)
    db=sqlite3.connect((base.parent/'counts.db').as_uri()+'?mode=ro',uri=True)
    for (sql,) in db.execute("select sql from sqlite_master where type='table'"):
        d.execute(sql)
    now=int(time.time())
    d.execute("insert into pairs values(?,'watch','CI',null,100,10,0,1)",(now-3605,))
    check('— 0')
    # Active usage with zero tool comparisons reports 0.0% instead of —.
    d.execute("insert into usage values('only-usage',?,'Codex','other',1000,400,100)",(now,))
    check('— 0','0.0% 0 700')
    d.execute("delete from usage where id='only-usage'")
    d.execute("insert into pairs values(?,'watch','CI',null,100,120,0,1)",(now,))
    check('-20.0% -20')
    d.execute("insert into pairs values(?,'delta','review',null,300,80,0,1)",(now,))
    d.execute("insert into attribution values(3,'Claude',1,null)")
    d.execute("insert into contexts values(1,?,'sample')",(now-3,))
    check('50.0% 200 ["Claude · sample", "Unattributed"]')
    # Last writer closes a WAL database, removing both transient sidecars.
    assert d.execute("pragma journal_mode=wal").fetchone()==('wal',)
    d.execute("insert into heartbeat values(?)",(now,))
    d.commit()
    d.close()
    assert not Path(str(p)+'-wal').exists()
    assert not Path(str(p)+'-shm').exists()
    d=sqlite3.connect(p)
    check('50.0% 200')
    d.execute("insert into pairs values(?,'delta','review',null,100,0,0,1)",(now,))
    check('60.0% 300')
    d.close()
    d=sqlite3.connect(p)
    check('60.0% 300')
    check('60.0% 300','— 0 0')
    for client,amount in [('Codex',300),('Claude',200),('Antigravity',180)]:
        d.execute("insert into usage values(?,?,?,'other',?,100,40)",(client,now,client,amount))
    # One linked reduction of 220 against 500 fresh+output tokens (800 incl. cache).
    check('60.0% 300','30.6% 220 500')
    d.execute("insert into pairs values(?,'watch','CI',null,100,500,0,1)",(now,))
    d.execute("insert into attribution values(5,'Codex',2,null)")
    check('-16.7% -100','-56.2% -180 500')
