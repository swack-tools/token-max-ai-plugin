import json, os, tempfile, time, subprocess
from pathlib import Path
from unittest.mock import patch
import meter, focus_meter

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    base=meter.B
    (root/"cache").symlink_to(base/"cache")
    meter.B=root
    now=int(time.time())
    d=meter.connect()
    for j,(client,var,op) in enumerate([("Codex","CODEX_THREAD_ID","read"),
                      ("Claude","CLAUDE_CODE_SESSION_ID","search"),
                      ("Antigravity","ANTIGRAVITY_CONVERSATION_ID","handoff")]):
        state={}
        meter.event(d,"first",now-1000,client,"other",8000,2000,50,"before",state)
        meter.event(d,"second",now-1,client,"other",104000,0,50,"after",state)
        meter.event(d,"second",now-1,client,"other",104000,0,50,"after",state)
        d.commit()
        with patch.dict(os.environ,{var:"test"},clear=True):
            for page in [1,2]:
                focus_meter.record(op,"hello world "*1000,json.dumps({"page":page}))
        rows=d.execute("select full,sent,client,sid from pairs join attribution on pair=pairs.rowid where op=? order by pair",("focus-"+op,)).fetchall()
        assert len(rows)==2 and rows[0][0]>1900 and rows[1][0]==0 and rows[1][1]>0
        assert rows[0][2:]==(client,meter.key((client,"test")))
    assert d.execute("select count(*),sum(changed),sum(idle) from loss").fetchone()==(3,3,2)
    assert focus_meter.status().count("1 cache drops")==3
    with patch.dict(os.environ,{},clear=True):
        focus_meter.record("read","abc","{\"test\":\"unknown token\"}")
    meter.identify(d,[dict(text='{"test":"unknown token"}')],now,"Claude",b'test')
    assert d.execute("select client from attribution where sid=?", (b'test',)).fetchone()==("Claude",)
    d.commit()
    output=subprocess.check_output([base/"MenuBar/TokenMax","--check",root/"counts.db","--detail"],text=True)
    assert "Signals 1.8% 3 3 312000" in output,output
    for k in ("Context handoffs","Targeted reads","Scoped searches"):
        assert k+" 19" in output,output
    print("PASS • attribution, repeat excerpts, cache signals, Swift totals")
