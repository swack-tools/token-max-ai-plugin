from pathlib import Path
import json
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] /
                       "plugins/token-max/skills/token-focus/scripts"))
from focus_signals import loop_risk, observer_event, observer_summary

LOOP = ('// @exec: {"yield_time_ms":65000}\nfor(let i=0;i<6;i++){'
        'const r=await tools.write_stdin({session_id:1,chars:"",yield_time_ms:55000});}')


class Observer(unittest.TestCase):
    def setUp(self):
        self.state = {}

    def send(self, t, name, cid="a", cell="c", source="", seconds=61, output=""):
        if name == "result":
            value = f"Script running with cell ID {cell}\nWall time {seconds} seconds\nOutput:\n{output}"
            return observer_event(self.state, "custom_tool_call_output",
                                  dict(call_id=cid, output=value), t, 100)
        raw = source if name == "exec" else json.dumps(dict(cell_id=cell))
        return observer_event(self.state, "function_call",
                              dict(call_id=cid, name=name, arguments=raw), t, 100)

    def test_loop(self):
        self.assertTrue(loop_risk(LOOP))
        self.assertFalse(loop_risk(LOOP.replace("65000", "340000")))
        self.assertTrue(loop_risk(LOOP.split("{const")[1].join(["do {const", " while(r.session_id)"])))
        self.assertFalse(loop_risk(LOOP.replace('chars:""', 'chars:"x"')))
        self.assertTrue(observer_summary([self.send(101, "exec", source=LOOP)])["alert"])

    def test_rollout(self):
        events = []
        for t, seconds in [(10, 1), (90, 31), (100, 61)]:
            self.send(t, "exec")
            self.send(t+seconds, "result", seconds=seconds)
            events.append(self.send(t+seconds, "wait"))
        self.assertEqual([x["phase"] for x in events], ["before", "inherited", "new"])
        self.assertEqual([x["seconds"] for x in events], [1, 31, 61])
        self.assertFalse(observer_summary(events)["alert"])

    def test_interleaved_resumes_and_reset(self):
        events = []
        for cell in "ab":
            self.send(120, "exec", cid=cell)
            self.send(121, "result", cid=cell, cell=cell)
        for cell in "ababaa":
            events.append(self.send(130, "wait", cid=cell, cell=cell))
            self.send(131, "result", cid=cell, cell=cell)
        self.assertEqual([x["streak"] for x in events], [0, 0, 1, 1, 2, 3])
        self.assertTrue(observer_summary(events)["alert"])
        self.send(132, "wait", cell="a")
        self.send(133, "result", cell="a", output="failure")
        self.assertIsNone(self.send(134, "wait", cell="a"))
        self.send(135, "result", cell="a")
        self.assertEqual(self.send(136, "wait", cell="a")["streak"], 1)
        self.assertNotIn("failure", str(self.state))
        observer_event(self.state, "task_complete", {}, 140, 100)
        self.assertFalse(self.state)

    def test_unknown_and_exit(self):
        self.send(100, "wait")
        self.send(101, "result")
        self.assertEqual(self.send(102, "wait")["phase"], "unknown")
        observer_event(self.state, "function_call_output",
                       dict(call_id="a", output="exit code 1"), 103, 100)
        self.assertIsNone(self.send(104, "wait"))

    def test_evidence(self):
        from focus_signals import rollout_evidence
        state = {}
        rollout_evidence(state, dict(role="developer", content=[dict(text="/token-max/0.7.3/skills")]))
        self.assertEqual(state, {"catalog": "0.7.3"})
        rollout_evidence(state, dict(role="user", content=[dict(
            text="AGENTS.md instructions · Default to observeJobs")]))
        self.assertTrue(state["policy"])
        self.assertNotIn("recovery_policy", state)
        rollout_evidence(state, dict(role="user", content=[dict(
            text="AGENTS.md instructions · tm-focus ranges KEY · tm-focus compare BASELINE")]))
        self.assertTrue(state["recovery_policy"])
        self.assertNotIn("runtime", state)
        rollout_evidence(state, dict(type="custom_tool_call_output",
                                     output="Output:\nprkit 0.7.2 (Token Max) · Made by swack-tools\n"))
        self.assertEqual(state["runtime"], "0.7.2")

    def test_termination_is_not_a_resume(self):
        from focus_signals import polling_event, wait_event
        result = dict(call_id="a", output="Script running with cell ID c\nWall time 1.0 seconds\nOutput:\n")
        cancel = dict(call_id="x", name="wait", arguments=json.dumps(dict(cell_id="c", terminate=True)))
        for _ in range(5):
            self.send(120, "exec")
            self.send(121, "result", seconds=1)
            self.assertIsNone(observer_event(self.state, "function_call", cancel, 122, 100))
            self.assertEqual(self.state["cells"], {})
            self.assertEqual(self.state["calls"], {})
        for detect, raw in [(polling_event, "tools.exec_command({})"),
                            (wait_event, LOOP.replace("65000", "1000"))]:
            state = {}
            detect(state, "custom_tool_call", dict(call_id="a", name="exec", input=raw))
            detect(state, "custom_tool_call_output", result)
            self.assertTrue(state)
            self.assertIsNone(detect(state, "function_call", cancel))
            self.assertFalse(state)

class Continuation(unittest.TestCase):
    def test_cli(self):
        import subprocess
        from focus_monitor import continuation
        self.assertEqual(continuation("x", 50)["yield_time_ms"], 340000)
        self.assertEqual(continuation("x", 370000)["yield_time_ms"], 370000)
        for args in [("",), ("x", 0), ("x", 10, -1)]:
            with self.assertRaises(ValueError):
                continuation(*args)
        raw = subprocess.check_output([sys.executable, str(Path(__file__).resolve().parents[1] / "plugins/token-max/skills/token-focus/scripts/focus.py"), "continue-cell",
                                       "g1:3", "--budget-ms", "370000", "--limit-ms", "45000"])
        self.assertEqual(json.loads(raw), dict(cell_id="g1:3", yield_time_ms=45000))

    def test_boundary(self):
        o = Observer()
        o.setUp()
        o.send(10, "exec")
        events = []
        for t in (20,30,40,50,100,110,120):
            o.send(t, "result")
            events.append(o.send(t, "wait"))
        self.assertFalse(observer_summary(events[:-1])["inherited_alert"])
        self.assertTrue(observer_summary(events)["inherited_alert"])
        self.assertFalse(observer_summary(events)["alert"])

    def test_sample(self):
        o = Observer()
        o.setUp()
        def sample(marker):
            o.send(101, "exec", source="write_stdin tm-observed-v1 ")
            o.send(102, "result")
            o.send(103, "wait")
            return observer_event(o.state, "function_call_output", dict(call_id="a", output=[
                dict(type="text", text="Script completed"), dict(type="text", text=marker)]), 110, 100)
        self.assertIsNone(sample("invalid"))
        missing = sample("tm-observed-v1 -1 0")
        self.assertIsNone(observer_summary([missing])["per_job_hour"])
        report = observer_summary([missing, sample("tm-observed-v1 300000 1")])
        self.assertEqual(report["watch_windows"], 1)
        self.assertEqual(report["per_job_hour"], 12)
