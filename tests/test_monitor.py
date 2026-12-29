import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from argparse import Namespace

SCRIPTS = Path(__file__).resolve().parents[1]/"plugins/token-max/skills/token-focus/scripts"
sys.path.insert(0, str(SCRIPTS))
import focus_monitor as monitor
from focus_signals import wait_event


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def cli(self, *cmd, code=0, cwd=None, seconds=2, windows=1):
        result = subprocess.run([sys.executable, str(SCRIPTS/"focus.py"), "monitor",
                                 "--seconds", str(seconds), "--windows", str(windows), "job", *cmd],
                                cwd=cwd or self.root, env=dict(HOME=str(self.root), PATH=os.environ["PATH"]),
                                capture_output=True, text=True, timeout=6)
        self.assertEqual(result.returncode, code, result.stderr)
        return json.loads(result.stdout)

    def test_outcomes_and_shared_lock(self):
        for state, code in monitor.RESULT.items():
            row = self.cli("--", "/bin/echo", state, code=code)
            self.assertEqual(row["event"], state)
        self.assertTrue(self.cli(code=3)["snapshot"])
        folder = Path(row["evidence"]).parent
        self.assertEqual(folder.stat().st_mode & 0o077, 0)
        with (folder/"lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.cli("--", "/missing", cwd=folder, code=75)["event"],
                             "already_observed")

    def test_auto_continue_within_authorization(self):
        row = self.cli("--", "/bin/echo", "running", code=124, seconds=1, windows=2)
        self.assertEqual(row["event"], "window_elapsed")
        self.assertEqual(row["state"], "running")

    def test_second_window_reports_failure_without_model_resume(self):
        clock = [0]
        def advance(seconds):
            clock[0] += seconds
        def probe(*args, **kwargs):
            kwargs["stdout"].write(b"running" if clock[0] < 4 else b"failure")
            return Namespace(returncode=0)
        with patch.object(monitor.subprocess, "run", probe), \
             patch.object(monitor.time, "monotonic", lambda: clock[0]), \
             patch.object(monitor.time, "sleep", advance):
            code = monitor.observe(self.root, Namespace(seconds=4, windows=2, probe=["test"]), None)
        self.assertEqual(code, 1)
        self.assertEqual(clock[0], 5)
        self.assertEqual(json.loads((self.root/"latest.json").read_text())["polls"], 2)

    def test_errors(self):
        for cmd in [("/missing",), ("/bin/echo", "success failure"),
                    (sys.executable, "-c", "import sys;print('success');print('failed',file=sys.stderr);sys.exit(1)")]:
            row = self.cli("--", *cmd, code=2)
            self.assertEqual(row["event"], "probe_error")
        self.assertTrue((Path(row["evidence"])/"1.err").read_text())
        self.assertEqual(self.cli("--", "/bin/sleep", "5", code=124, seconds=1)["event"],
                         "probe_timeout")

    def test_resume(self):
        self.assertEqual(self.cli("--", "/bin/echo", "queued", code=124, seconds=1)["event"],
                         "window_elapsed")
        self.assertEqual(self.cli("--", "/bin/echo", "running", code=10)["event"], "changed")
        self.assertEqual(self.cli("--", "/bin/echo", "success")["event"], "success")

    def test_backoff(self):
        states = iter(["running"]*6+["failure"])
        def probe(*args, **kwargs):
            kwargs["stdout"].write(next(states).encode())
            return Namespace(returncode=0)
        with patch.object(monitor.subprocess, "run", probe), patch.object(monitor.time, "sleep") as sleep:
            self.assertEqual(monitor.observe(self.root, Namespace(seconds=300, windows=1, probe=["test"]), None), 1)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [5, 10, 20, 40, 60, 60])
        self.assertEqual(json.loads((self.root/"latest.json").read_text())["unchanged"], 5)

    def test_wait_pair(self):
        raw = '// @exec: {"yield_time_ms":1000}\nawait tools.write_stdin({chars:"",yield_time_ms:55000})'
        output = 'Script running with cell ID g1:2\nWall time 1.0 seconds\nOutput:\n'
        def pair(src=raw, result=output, cell="g1:2"):
            s = {}
            wait_event(s, "custom_tool_call", dict(name="exec", call_id="a", input=src))
            wait_event(s, "custom_tool_call_output", dict(call_id="a", output=result))
            wait_event(s, "token_count", dict(info=dict(last_token_usage=dict(
                input_tokens=120, cached_input_tokens=98, output_tokens=30))))
            wait_event(s, "compacted", {})
            wait_event(s, "turn_context", {})
            return wait_event(s, "function_call", dict(name="wait", arguments=json.dumps(dict(cell_id=cell))))
        self.assertEqual(pair(), ("premature", 22, 30))
        self.assertIsNone(pair(cell="other"))
        self.assertIsNone(pair(raw.replace("1000", "65000")))
        for result in [output+"failure", output.replace("1.0", "60.0"), "Sleep completed.",
                       '{"exit_code":124}', '{"exit_code":1}', '{"exit_code":0}']:
            self.assertIsNone(pair(result=result))
