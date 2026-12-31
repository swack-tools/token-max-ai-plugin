import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]/"plugins/token-max/skills/token-focus/scripts"
sys.path.insert(0, str(SCRIPTS))
import focus_signals as signals
import focus_work


class WorkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.env = dict(HOME=tmp.name, PATH=os.environ["PATH"], CODEX_THREAD_ID="one")

    def invoke(self, *args, data="", code=0):
        p = subprocess.run([sys.executable, str(SCRIPTS/"focus.py"), *args],
                           input=data, capture_output=True, text=True, env=self.env, cwd=self.dir)
        self.assertEqual(p.returncode, code, p.stderr)
        return json.loads(p.stdout) if p.stdout else None

    def test_report_runs_every_time(self):
        source = self.dir/"value"
        args = ("report", "turn", "--", sys.executable, "-c",
                "from pathlib import Path; print(Path('value').read_text()); "
                "open('runs','a').write('x')")
        source.write_text("one")
        first = self.invoke(*args)
        self.assertEqual(first["status"], "first")
        self.assertEqual(self.invoke(*args)["status"], "unchanged")
        self.assertEqual((self.dir/"runs").read_text(), "xx")
        source.write_text("two")
        changed = self.invoke(*args)
        self.assertIn("+two", changed["text"])
        self.assertEqual(changed["previous"], first["evidence"])
        source.unlink()
        failed = self.invoke(*args, code=1)
        self.assertIn("FileNotFoundError", Path(failed["evidence"]).read_text())
        source.write_text("two")
        self.assertEqual(self.invoke(*args)["status"], "first")
        self.assertEqual(self.invoke(*args, "other")["status"], "first")
        self.env["CODEX_THREAD_ID"] = "two"
        self.assertEqual(self.invoke(*args)["status"], "first")

    def test_report_preserves_unusual_output(self):
        for data in (b"\xff", b"\0", b"x"*(focus_work.LIMIT+1)):
            (self.dir/"raw").write_bytes(data)
            r = self.invoke("report", "turn", "--", sys.executable, "-c",
                            "import sys; sys.stdout.buffer.write(open('raw','rb').read())")
            self.assertEqual(r["status"], "inspect")
            self.assertEqual(Path(r["evidence"]).read_bytes(), data)
        self.assertEqual(self.invoke("report","turn","--","./missing",code=125)["status"],"failed")

    def test_lines(self):
        sample = self.dir/"file"
        sample.write_text("one\ntwo\nthree\n")
        args = ("lines", sample, "1", "2", "reset1")
        self.invoke(*args)
        repeat = self.invoke(*args)
        ack = "--ack=" + repeat["receipt"]
        self.assertIn(ack, repeat["hint"])
        self.assertEqual(self.invoke(*args, ack)["reused"], [[1, 2]])
        self.assertNotIn("receipt", self.invoke(*args, "--reviewer", "peer"))
        self.invoke(*args, "--reviewer", "peer", ack, code=2)
        self.assertIn("fallback", self.invoke(*args[:-1], "reset2", ack))

    def test_complete_compact_diff(self):
        path = self.dir/"data"
        args = ("report", "--auto", "turn", "--", sys.executable, "-c",
                "print(open('data').read())")
        prefix = "".join(f"row {i}\n" for i in range(140))
        path.write_text(prefix+"before")
        self.assertTrue(self.invoke(*args)["full"])
        path.write_text(prefix+"after")
        result = self.invoke(*args)
        self.assertFalse(result["full"])
        self.assertFalse(result["truncated"])
        self.assertEqual(result["text"], focus_work.changes(prefix+"before\n", prefix+"after\n", context=0)[1])
        self.assertEqual(self.invoke(*args)["status"], "unchanged")

    def test_tight_diff(self):
        old = "a\nb\nc\nd\ne\nf"
        new = "a\nX\nc\nd\ne\nf\n"
        _, delta, cut = focus_work.changes(old, new, context=0)
        self.assertFalse(cut)
        self.assertIn("@@ -2 +2 @@\n-b\n+X", delta)
        self.assertIn("@@ -6 +6 @@\n-f\n\\ No newline\n+f", delta)

    def test_auto(self):
        p = self.dir/"data"
        args = ("report", "--auto", "turn", "--", sys.executable, "-c",
                "print(open('data').read())")
        p.write_text("one")
        self.assertTrue(self.invoke(*args)["full"])
        self.assertEqual(self.invoke(*args)["status"], "unchanged")
        p.write_text("two")
        self.assertEqual(self.invoke(*args)["text"], "two\n")
        p.write_text("x"*3000)
        truncated = self.invoke(*args)
        self.assertTrue(truncated["truncated"])
        self.assertEqual(Path(truncated["previous"]).read_text(), "two\n")
        self.assertEqual(Path(truncated["evidence"]).read_text(), "x"*3000+"\n")
        p.unlink()
        self.assertTrue(Path(self.invoke(*args, code=1)["evidence"]).is_file())

    def test_delta(self):
        f = self.dir/"sample"
        f.write_bytes(b"line\r\nold\n")
        a = self.invoke("delta", "../key", f)
        self.assertEqual(Path(a["evidence"]).stat().st_mode & 0o077, 0)
        self.assertEqual(self.invoke("delta", "../key", f)["status"], "unchanged")
        f.write_bytes(b"line\r\nnew")
        b = self.invoke("delta", "../key", f)
        self.assertIn("-old", b["text"])
        self.assertEqual(Path(b["previous"]).read_bytes(), b"line\r\nold\n")
        f.write_bytes(b"x"*10000)
        self.assertTrue(self.invoke("delta", "../key", f)["truncated"])
        f.write_bytes(b"x"*1048577)
        self.invoke("delta", "../key", f, code=2)
        f.write_bytes(b"\0")
        self.invoke("delta", "../key", f, code=2)

    def test_standalone_leaves_meter_install_path_free(self):
        meter = self.dir / ".local/share/token-max-meter"
        self.invoke("resume", "missing", code=2)
        self.assertFalse(meter.exists())
        note = {k: "value" for k in focus_work.FIELDS}
        self.invoke("checkpoint", "saved", data=json.dumps(note))
        meter.mkdir(parents=True, exist_ok=False)
        self.assertEqual(self.invoke("resume", "saved"), note)
        self.assertEqual(list(meter.iterdir()), [])

    def test_checkpoint(self):
        note = {k:"value" for k in focus_work.FIELDS}
        saved = self.invoke("checkpoint", "a", data=json.dumps(note))
        manifest = Path(saved["manifest"])
        self.assertFalse(manifest.stat().st_mode & 0o077)
        obj = json.loads(manifest.read_text())
        self.assertEqual(obj["handoff"], note)
        self.assertEqual(obj["ownership"], "unchanged")
        self.assertEqual(obj["checkpoint"], Path(saved["evidence"]).name)
        self.invoke("checkpoint", "a", data="{}", code=2)
        self.assertEqual(self.invoke("resume", "a"), note)
        self.env["CODEX_THREAD_ID"] = "two"
        self.invoke("resume", "a", code=2)

    def test_checks(self):
        a = json.dumps([sys.executable,"-c","print('failure');exit(7)"])
        b = json.dumps([sys.executable,"-c","print('pass')"])
        args = ["verify","batch","--check",a,"--check",b]
        first = self.invoke(*args,code=7)
        again = self.invoke(*args,code=7)
        self.assertEqual(again["changed"],[])
        self.assertEqual(again["failed"],{"1":7})
        self.assertNotEqual(first["evidence"],again["evidence"])
        self.assertEqual(Path(again["evidence"]).with_name("2.log").read_text(),"pass\n")
        self.assertEqual(self.invoke("verify","batch","--check",b)["removed"],1)
        self.invoke("verify","bad","--check","[]",code=2)
        self.invoke("verify","bad","--check",'["/missing/command"]',code=125)

    def test_signals(self):
        state = {"after":2}
        value = "sample"*100
        for i in range(100):
            signals.output(state,i,[dict(text=value)])
            signals.request(state,i,20000,110000)
        self.assertNotIn("sample",json.dumps(state))
        r = signals.summarize(state,101)
        self.assertEqual(r,[60000,59400,0,100,40000,100,110000])
        self.assertEqual(len(signals.hints(r)),3)
        self.assertFalse(any(signals.summarize(state,4000)))
        self.assertFalse(state["lines"])
