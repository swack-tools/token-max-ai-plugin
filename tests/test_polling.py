import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1] / "plugins/token-max/skills/token-focus"
sys.path.insert(0, str(ROOT / "scripts"))
from focus_monitor import wait_plan
from focus_signals import polling_event, polling_summary


class Polling(unittest.TestCase):
    def test_plan(self):
        self.assertEqual(wait_plan(6, ["55000", "55000"])["yield_time_ms"], 340000)
        self.assertEqual(wait_plan(2, ["55000,10000", "60000"])["yield_time_ms"], 140000)
        for rounds, lanes in [(0, ["5000"]), (1, []), (1, ["-1"]), (100, ["300000,"*3+"300000"])]:
            with self.assertRaises(ValueError):
                wait_plan(rounds, lanes)
        out = subprocess.check_output([sys.executable, ROOT/"scripts/focus.py", "wait-plan", "55000"])
        self.assertEqual(json.loads(out)["yield_time_ms"], 65000)

    def test_events(self):
        state = {}
        def call(name="wait", cell="c"):
            return polling_event(state, "function_call", dict(name=name, call_id="x",
                arguments=json.dumps(dict(cell_id=cell)) if name == "wait" else "tools.exec_command({})"))
        def output(seconds, extra=""):
            polling_event(state, "function_call_output", dict(call_id="x", output=
                f"Script running with cell ID c\nWall time {seconds} seconds\nOutput:\n{extra}"))
        call("exec")
        output(1)
        self.assertEqual(call(), "launch")
        output(2)
        self.assertEqual(call(), "short_resume")
        output(66)
        self.assertEqual(call(), "resume")
        output(1, "failure")
        self.assertIsNone(call())
        output(1)
        self.assertIsNone(call(cell="different"))
        call("exec")
        output(4)
        self.assertIsNone(call())
        output(1)
        polling_event(state, "turn_aborted", {})
        self.assertIsNone(call())
        self.assertNotIn("failure", str(state))

    def test_summary(self):
        self.assertIsNone(polling_summary(0, 0, 0, 0)["per_100"])
        self.assertEqual(polling_summary(20, 2, 3, 0)["per_100"], 25)
        self.assertTrue(polling_summary(20, 2, 3, 0)["alert"])
        self.assertTrue(polling_summary(20, 0, 0, 5)["alert"])
        self.assertFalse(polling_summary(20, 0, 0, 4)["alert"])

    def test_parallel_helper(self):
        code = (ROOT/"SKILL.md").read_text().split("```js\n")[1].split("```")[0]
        subprocess.run(["node", "--input-type=module", "-e", code + """
          import assert from "node:assert/strict";
          const waits=[], events=[], calls=[0,0,0,0], text=v=>events.push(v), yield_control=async()=>{};
          const tools={write_stdin:async ({session_id:id,yield_time_ms})=>{
            calls[id]++; if(id===3) waits.push(yield_time_ms);
            if(id===0) throw Error("probe");
            if(id===1) return {exit_code:1};
            if(id===2) return {session_id:id,output:"change"};
            return {session_id:id,output:""};
          }};
          await assert.rejects(observeJobs([1,1]));
          await observeJobs([0,1,2,3]);
          assert.deepEqual(calls,[1,1,1,3]);
          assert.equal(events.length,4);
          assert.deepEqual(waits,[55000,110000,165000]);
          assert.match(events.find(v=>v.session_id===0).error,/probe/);
        """], check=True)

    def test_dashboard_boundaries(self):
        from focus_signals import polling_dashboard
        rows = [(300, "a", 10), (3600, "a", 10), (3600, "b", 12)]
        events = [(0, "a", 99, 0, 0), (300, "a", 2, 1, 0), (3600, "a", 2, 0, 0),
                  (3600, "c", 1, 0, 0), (3900, "b", 6, 0, 0)]
        result = polling_dashboard(rows, events, 3650)
        self.assertTrue(result["a"]["alert"])
        self.assertEqual(result["a"]["per_100"], 25)
        self.assertEqual(result["b"]["per_100"], 0)
        self.assertIsNone(result["c"]["per_100"])
