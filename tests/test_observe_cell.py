import subprocess
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] /
                       "plugins/token-max/skills/token-focus/scripts"))
from focus_monitor import observer_cell
from focus_signals import loop_risk, observer_event, observer_summary


class Cells(unittest.TestCase):
    def test_budget(self):
        for ids, launches, watch, outer in [([1],0,False,340000),([],2,False,370000),
                                            ([1],0,True,310000),([],1,True,340000)]:
            cell = observer_cell(ids, launches, watch)
            self.assertIn(str(outer), cell.splitlines()[0])
            self.assertFalse(loop_risk(cell))
        for args in [([],), ([1,1],), ([0],), ([2**53],), ([1],1), ([],2,True)]:
            with self.assertRaises(ValueError):
                observer_cell(*args)

    def test_batch(self):
        for ids, count, watch in [([1],0,False),([],1,True)]:
            with self.assertRaises(ValueError):
                observer_cell(ids, count, watch, True)
        for batch in (True, False):
            cell = observer_cell([1,2,3,4,5,6], batch=batch)
            script = """
import assert from "node:assert/strict";
let yields=0;
const results=[],text=x=>results.push(x),yield_control=async()=>{yields++};
const tools={write_stdin:async({session_id:id})=>{
  if(id===2)return {exit_code:1,output:""};
  if(id===3)return {exit_code:0,output:"important"};
  if(id===4)throw Error("probe");
  if(id===5)return {session_id:99,output:""};
  return {exit_code:0,output:""};
}};
""" + cell + """
assert.equal(results.length,7);
assert.match(results[3].error,/probe/);
assert.equal(yields,0);"""
            subprocess.run(["node","--input-type=module","-e",script],check=True)

    def test_staggered_results(self):
        for batch in (True, False):
            cell = observer_cell([1,2,3], batch=batch)
            script = """
import assert from "node:assert/strict";
let yields=0;
const results=[],text=x=>results.push(x),yield_control=async()=>{yields++};
const tools={write_stdin:async({session_id:id})=>{
  if(id===3) {
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(yields,1);
    assert.equal(results.length,2);
  }
  return {exit_code:id===1?1:0,output:""};
}};
""" + cell + """
assert.equal(results.length,4);
assert.equal(yields,1);
assert.equal(results[0].result.exit_code,1);
"""
            subprocess.run(["node","--input-type=module","-e",script],check=True)

    def test_replay(self):
        subprocess.run(["node", "scripts/benchmark_waits.mjs"], check=True,
                       cwd=Path(__file__).resolve().parents[1])

    def test_adaptive(self):
        source = ('// @exec: {"yield_time_ms":65000}\n'
                  'for(const yield_time_ms of [55000,110000,165000]){'
                  'await tools.write_stdin({session_id:id,chars:"",yield_time_ms});}')
        self.assertTrue(loop_risk(source))
        self.assertFalse(loop_risk(source.replace("65000}", "340000}")))
        self.assertTrue(loop_risk('const times=[55000,110000,165000];' +
                                  source.splitlines()[1].replace('[55000,110000,165000]', 'times')))
        self.assertTrue(loop_risk('const ms=50000;while(r.session_id){'
                                  'await tools.write_stdin({chars:"",yield_time_ms:ms})}'))

    def test_overlap(self):
        for other, alert in [('tools.exec_command({})',False), ('tools.write_stdin({})',True)]:
            state, events = {}, []
            for i in range(5):
                def send(name, cid, src):
                    return observer_event(state, "function_call", dict(name=name,call_id=cid,input=src),120,100)
                send("exec","a","tools.exec_command({})")
                observer_event(state, "function_call_output", dict(call_id="a",output=[
                    dict(type="input_text",text="Script running with cell ID c\nWall time 0 seconds\nOutput:\n")]),121,100)
                send("exec","b",other)
                events.append(send("wait","z",'{"cell_id":"c"}'))
            summary=observer_summary(events)
            self.assertEqual(summary["alert"],alert)
            self.assertEqual(summary["fast"],5)

    def test_structured_progress(self):
        state={}
        def send(kind, t, **kw):
            return observer_event(state, kind, dict(call_id="a",**kw), t,100)
        send("custom_tool_call",91,**{"input":"", "name":"exec"})
        header=dict(type="input_text",text="Script running with cell ID c\nWall time 61 seconds\nOutput:\n")
        for parts in [[header,dict(type="input_text",text="progress")],[header]]:
            send("function_call_output",110,output=parts)
            event=send("function_call",111,**{"name":"wait","arguments":'{"cell_id":"c"}'})
            if len(parts)>1:
                self.assertIsNone(event)
        self.assertEqual(event["phase"],"inherited")
        self.assertNotIn("progress",str(state))
