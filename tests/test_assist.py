"""Exercise real command-line transactions in an isolated client."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "skills/token-focus/scripts/focus.py"


class Assisted(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(HOME=tmp.name, PATH=os.environ["PATH"], CODEX_THREAD_ID="one")
        self.file = self.root / "sample"
        self.file.write_text("alpha\nβeta\ngamma\n")
        self.read = ["read", "sample", "--context", "turn"]

    def call(self, *args, fail=False, stdin=None):
        c = subprocess.run([sys.executable, CLI, *args], env=self.env, cwd=self.root,
                           text=True, capture_output=True, input=stdin)
        if fail:
            self.assertNotEqual(c.returncode, 0)
            return
        self.assertEqual(c.returncode, 0, c.stderr)
        return json.loads(c.stdout)

    def test_quick_slice(self):
        args = ["slice", "sample", "2:3", "1:2"]
        page = self.call(*args)
        self.assertEqual(page["text"], "1 alpha\n2 βeta\n3 gamma\n")
        self.assertTrue(page["slice"])
        self.assertEqual(page["deduplicated"], 1)
        self.assertNotIn("receipt", page)
        for extra in (["0:1"], ["4:2"], ["--inspected"], ["1:2"]*15):
            self.call(*args, *extra, fail=True)
        self.file.write_text("test\n"*500)
        first = self.call("slice", "sample", "1:500")
        self.assertTrue(first["compact"])
        self.assertIsNotNone(first["next"])
        self.call("slice", "sample", "1:499", "--cursor", first["next"], fail=True)
        review = self.call("slice", "sample", "1:50", "--reviewer", "independent")
        self.assertTrue(review["text"].startswith("1 test"))

    def test_print_range_route(self):
        page = self.call("sed", "-n", "1,2p;2,3p", "sample")
        self.assertTrue(page["numeric"])
        self.assertEqual(page["deduplicated"], 1)
        self.assertEqual(page["text"], self.call("slice", "sample", "1:3")["text"])
        self.assertNotIn("receipt", page)
        for bad in ("1,2p;w file", "1,2p;q", "1:3", "0,2p"):
            self.call("sed", "-n", bad, "sample", fail=True)
        self.call("sed", "-i", "1,2p", "sample", fail=True)
        self.assertFalse((self.root/"file").exists())

    def test_shared_budget(self):
        self.file.write_text("test\n"*500)
        args = ["slice", "sample", "1,250p;201,500p", "--batch-size", "4"]
        first = self.call(*args)
        self.assertLessEqual(len(first["text"].encode()), 450)
        self.assertTrue(first["next"])
        second = self.call(*args, "--cursor", first["next"])
        self.assertEqual(second["start"], first["through"]+1)
        for bad in ("1,3p;q", "1,3p;", "1,3e", "1,3p;4,5p;w file"):
            self.call("slice", "sample", bad, fail=True)
        self.call(*args, "--page-bytes", "300", fail=True)
        self.call("slice", "sample", "1:3", "--batch-size", "9", fail=True)

    def test_sibling_delivery(self):
        sys.path.insert(0, str(CLI.parent))
        self.addCleanup(sys.path.pop, 0)
        import focus_signals as fs
        page = self.call("slice", "sample", "1:3")
        raw = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
        state = {}
        fs.output(state, 200, "Warning: truncated output\n"+raw+"\n"+raw[:-6])
        fs.output(state, 201, raw.replace("alpha", "other"))
        fs.output(state, 202, raw)
        stats = fs.pressure(state, 205)
        self.assertEqual((stats["read_uncertain"], stats["read_pages"], stats["intact_siblings"]), (2, 2, 1))

    def test_numeric_delivery_and_clipped_repeats(self):
        sys.path.insert(0, str(CLI.parent))
        self.addCleanup(sys.path.pop, 0)
        import focus_signals as fs
        page = self.call("sed", "-n", "1,3p", "sample")
        raw = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
        state = {}
        rows = "\n".join(str(i)+"x"*100 for i in range(110))
        fs.output(state, 201, rows)
        fs.output(state, 202, "Warning: truncated output\n"+rows+"\n"+raw+"\n"+raw[:-4])
        stats = fs.pressure(state, 203)
        self.assertEqual((stats["numeric_complete"], stats["read_malformed"]), (1, 1))
        self.assertTrue(any("report --auto" in a for a in stats["alerts"]))
        self.assertEqual(fs.pressure(state, 5000)["numeric_complete"], 0)

    def test_retained_media(self):
        sys.path.insert(0, str(CLI.parent))
        self.addCleanup(sys.path.pop, 0)
        import focus_signals as fs
        state = {}
        image = dict(type="input_image", image_url="private")
        for t in (201, 201, 202):
            fs.compacted(state, t, dict(replacement_history=[
                None, dict(content=[image, None]), dict(output=[image]), dict(content="text")]))
        stats = fs.pressure(state, 203)
        self.assertEqual((stats["media_resets"], stats["retained_images"]), (2, 4))
        self.assertNotIn("private", str(state))
        self.assertEqual(fs.pressure(state, 8000)["media_resets"], 0)

    def test_retained_page(self):
        sys.path.insert(0, str(CLI.parent))
        self.addCleanup(sys.path.pop, 0)
        import focus_signals as fs
        self.file.write_text("unchanged source " * 4 + "\n" + "line\n" * 29)
        page = self.call("lines", "sample", "1", "30", "fresh")
        def encode(data):
            return json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        raw = encode(page)
        self.assertEqual(self.call("check-page", stdin=raw)["receipt"], page["receipt"])
        clipped = encode(dict(page, text="line\n"*24))
        for bad in (raw[:-10], clipped, raw.replace("line", "lost")):
            self.call("check-page", stdin=bad, fail=True)
        state = {}
        fs.output(state, 200, clipped)
        quoted = encode(dict(page, text=page["text"].replace("line", "Warning: truncated output")))
        fs.output(state, 201, quoted)
        self.assertEqual(fs.recovery(state, 201)["truncated"], 0)
        fs.output(state, 202, "Warning: truncated output\n"+raw)
        legacy = dict(page)
        del legacy["stamp"]
        fs.output(state, 202, "Warning: truncated output\n"+encode(legacy))
        fs.output(state, 203, encode(self.call("slice", "sample", "1:3", "7:8")))
        stats = fs.pressure(state, 205)
        self.assertEqual((stats["read_uncertain"], stats["read_pages"], stats["slice_complete"]), (3, 2, 1))
        self.assertEqual((stats["read_damaged"], stats["read_unsealed"]), (2, 1))
        self.assertTrue(stats["alerts"])
        retry = self.call("lines", "sample", "1", "30", "retry", "--full", "--page-bytes", "1800")
        self.assertEqual(retry["through"], 30)
        self.assertNotIn("reused", retry)

    def test_preflight(self):
        args = ["lines", "missing", "8", "10", "turn", "--also", "2", "8", "--also", "12", "13"]
        self.assertEqual(self.call(*args, "--plan"),
                         {"requested_ranges": [[2, 10], [12, 13]], "potential_duplicates": 1})
        for extra in (["--also", "9", "8"], ["--cursor", "1"], ["--also", "1", "2"] * 14):
            self.call(*args, "--plan", *extra, fail=True)

    def test_compact(self):
        source = "β  \n" * 39 + "last"
        self.file.write_text(source)
        args = ["lines", "sample", "1", "21", "turn", "--also", "20", "40", "--compact"]
        page = self.call(*args)
        self.assertTrue(page["compact"])
        self.assertEqual(page["text"], source)
        self.assertEqual(page["deduplicated"], 2)
        self.assertTrue(self.call(*args, "--reviewer", "second")["text"].startswith("1 "))
        gap = self.call("lines", "sample", "1", "20", "gap", "--also", "22", "40", "--compact")
        self.assertNotIn("compact", gap)
        first = self.call(*args, "--page-bytes", "140")
        self.assertIsNotNone(first["next"])
        self.assertTrue(self.call(*args[:-1])["compact"])
        self.assertTrue(self.call(*args[:-1], "--numbered")["text"].startswith("1 "))
        self.call(*args[:-1], "--numbered", "--cursor", first["next"], fail=True)
        rest = self.call(*args, "--cursor", first["next"])
        self.assertEqual(first["text"] + rest["text"], source)

    def test_bundle(self):
        args = ["lines", "sample", "2", "3", "turn", "--also", "1", "2", "--also", "2", "9"]
        page = self.call(*args)
        self.assertEqual(page["text"], "1 alpha\n2 βeta\n3 gamma\n")
        self.assertEqual(page["ranges"], [[1, 3]])
        self.assertEqual(page["deduplicated"], 3)
        self.assertEqual(self.call("read-stats")["counts"]["deduplicated"], 3)
        review = self.call(*args, "--reviewer", "independent")
        self.assertEqual(page["text"], review["text"])
        self.assertNotIn("receipt", review)
        for pair in [("4","5"), ("0","2"), ("3","1")]:
            self.call(*self.read, "--also", *pair, fail=True)
        self.call(*self.read, *(["--also", "1", "2"] * 16), fail=True)

    def test_bundle_gaps_and_cursor(self):
        args = [*self.read, "--end", "1", "--also", "3", "3"]
        page = self.call(*args)
        self.assertEqual(page["ranges"], [[1, 1], [3, 3]])
        self.assertEqual(self.call(*self.read, "--ack", page["receipt"])["text"], "2 βeta\n")
        first = self.call(*args, "--page-bytes", "9")
        self.assertEqual(first["through"], 1)
        self.call(*self.read, "--cursor", first["next"], fail=True)
        last = self.call(*args, "--cursor", first["next"])
        self.assertEqual(last["start"], 3)
        self.assertEqual(last["text"], "3 gamma\n")
        self.assertIsNone(last["next"])

    def test_inspected_serial_reads(self):
        self.call(*self.read, "--end", "1")
        self.call("lines", "sample", "3", "3", "turn")
        page = self.call(*self.read, "--inspected")
        self.assertEqual(page["reused"], [[1, 1], [3, 3]])
        self.assertEqual(page["text"], "2 βeta\n")
        self.assertTrue(page["automatic"])
        self.assertEqual(self.call(*self.read, "--inspected")["text"], "")
        self.assertEqual(self.call("read-stats")["counts"]["auto_reused"], 5)
        self.assertIn("alpha", self.call(*self.read)["text"])
        self.call(*self.read, "--full")
        self.assertIn("alpha", self.call(*self.read, "--inspected")["text"])

    def test_auto_boundaries(self):
        self.call(*self.read)
        for extra in [["--context", "other"], ["--revision", "r"], ["--base", "b"],
                      ["--reviewer", "peer"]]:
            self.assertIn("gamma", self.call(*self.read, "--inspected", *extra)["text"])
        self.call("read", "sample", "--inspected", fail=True)
        self.call(*self.read, "--inspected", "--full", fail=True)
        self.env["CODEX_THREAD_ID"] = "two"
        self.assertIn("alpha", self.call(*self.read, "--inspected")["text"])
        del self.env["CODEX_THREAD_ID"]
        self.assertIn("alpha", self.call(*self.read, "--inspected")["text"])
        self.env["CODEX_THREAD_ID"] = "one"
        self.file.write_text("alpha\nβeta\nchanged\n")
        self.assertIn("alpha", self.call(*self.read, "--inspected")["text"])

    def test_auto_cursor(self):
        partial = self.call(*self.read, "--page-bytes", "10")
        self.call(*self.read, "--cursor", partial["next"])
        first = self.call(*self.read, "--inspected", "--page-bytes", "10")
        self.assertIn("alpha", first["text"])
        self.assertIn("gamma", self.call(*self.read, "--inspected", "--cursor", first["next"])["text"])
        self.call(*self.read, "--start", "3")
        self.call(*self.read, "--inspected", "--cursor", first["next"], fail=True)

    def test_receipt_union(self):
        a = self.call(*self.read, "--end", "1")["receipt"]
        b = self.call(*self.read, "--start", "3")["receipt"]
        pair = a + "," + b
        combined = self.call(*self.read, "--ack", pair)
        self.assertEqual(combined["text"], "2 βeta\n")
        self.assertEqual(combined["reused"], [[1, 1], [3, 3]])
        self.assertEqual(self.call(*self.read, "--ack", combined["receipt"])["text"], "")
        for bad in (pair + ",", a + ",expired", "," + b):
            self.assertIn("alpha", self.call(*self.read, "--ack", bad)["text"])
        self.call(*self.read, "--ack", ",".join([a]*17), fail=True)
        self.assertIn("gamma", self.call(*self.read, "--reviewer", "independent", "--ack", pair)["text"])
        self.file.write_text("changed\nβeta\ngamma\n")
        self.assertIn("gamma", self.call(*self.read, "--ack", pair)["text"])

    def test_receipt_union_cursor(self):
        a = self.call(*self.read, "--end", "1")["receipt"]
        b = self.call(*self.read, "--start", "3")["receipt"]
        first = self.call(*self.read, "--ack", a+","+b, "--page-bytes", "2")
        self.assertTrue(first["next"])
        self.call(*self.read, "--ack", b, "--cursor", first["next"], fail=True)
        last = self.call(*self.read, "--ack", a+","+b, "--cursor", first["next"])
        self.assertEqual(last["text"], "2 βeta\n")
        self.assertIsNone(last["next"])

    def test_overlap(self):
        a = self.call(*self.read, "--end", "2")
        b = self.call(*self.read, "--start", "2", "--ack", a["receipt"])
        self.assertEqual(b["reused"], [[2, 2]])
        self.assertEqual(b["text"], "3 gamma\n")
        self.assertEqual(self.call(*self.read, "--ack", b["receipt"])["text"], "")
        self.assertEqual(self.call("read-stats")["counts"]["reused"], 4)
        self.assertIn("alpha", self.call(*self.read, "--full")["text"])

    def test_isolation(self):
        token = self.call(*self.read)["receipt"]
        for extra in [["--context", "other"], ["--reviewer", "alice"], ["--base", "other"],
                      ["--revision", "new"]]:
            self.assertIn("alpha", self.call(*self.read, "--ack", token, *extra)["text"])
        self.env["CODEX_THREAD_ID"] = "two"
        self.assertIn("alpha", self.call(*self.read, "--ack", token)["text"])
        self.env.clear()
        self.env.update(PATH=os.environ["PATH"], HOME=str(self.root))
        self.assertNotIn("receipt", self.call(*self.read))

    def test_cursor(self):
        page = self.call(*self.read, "--page-bytes", "10")
        self.assertEqual(page["through"], 1)
        self.assertIn("βeta", self.call(*self.read, "--cursor", page["next"])["text"])
        self.file.write_text("one\ntwo\nthree\n")
        self.call(*self.read, "--cursor", page["next"], fail=True)
        fallback = self.call(*self.read, "--ack", page["receipt"], "--page-bytes", "8")
        self.assertIn("fallback", fallback)
        self.assertIn("two", self.call(*self.read, "--cursor", fallback["next"])["text"])

    def test_reset(self):
        a = self.call(*self.read, "--page-bytes", "10")
        note = dict.fromkeys("goal helpers decisions completed evidence risks next gates".split(), "ok")
        self.call("checkpoint", "task", stdin=json.dumps(note))
        resumed = self.call("resume", "task", "--brief")
        self.assertEqual(resumed["interrupted_reads"], 1)
        self.assertIn("alpha", self.call(*self.read, "--ack", a["receipt"])["text"])

    def test_git(self):
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root, env=self.env, text=True)
        git("init", "-q")
        git("add", "sample")
        git("-c", "user.name=Fixture", "-c", "user.email=test@example.org", "commit", "-qm", "test")
        cmd = ["git-diff", "--base", git("rev-parse", "HEAD").strip(), "--context", "a"]
        self.file.write_text("new\n")
        a = self.call(*cmd)
        self.assertIn("+new", a["text"])
        self.assertEqual(self.call(*cmd, "--ack", a["receipt"])["status"], "unchanged")
        self.file.write_text("later\n")
        b = self.call(*cmd, "--ack", a["receipt"])
        self.assertIn("++later", b["text"])
        self.assertEqual(self.call(*cmd, "--reviewer", "b", "--ack", a["receipt"])["status"], "first")
        self.call(*cmd, "--base", "HEAD", fail=True)

    def test_signal(self):
        sys.path.insert(0, str(CLI.parent))
        self.addCleanup(sys.path.pop, 0)
        from focus_signals import rollout_evidence
        a = self.call(*self.read)
        b = self.call(*self.read, "--ack", a["receipt"])
        payload = json.dumps(b, separators=(",", ":"))
        state = {}
        for text in [payload[:-1], payload]:
            rollout_evidence(state, dict(type="custom_tool_call_output", output=[dict(text=text)]))
        self.assertEqual(state["read_pages"], 1)
        self.assertEqual(state["read_reused"], 3)
        self.assertNotIn("alpha", str(state))

    def test_no_silent_reuse_or_unseen_rows(self):
        first = self.call(*self.read, "--page-bytes", "10")
        again = self.call(*self.read)
        self.assertTrue(again["text"].startswith("1 alpha"))
        partial = self.call(*self.read, "--ack", first["receipt"])
        self.assertEqual(partial["reused"], [[1, 1]])
        self.assertEqual(partial["text"], "2 βeta\n3 gamma\n")
        self.call(*self.read, "--cursor", first["next"], "--end", "2", fail=True)
        self.call(*self.read, "--full", "--ack", first["receipt"], fail=True)

    def test_escaped_budget(self):
        self.file.write_text('β' * 1200 + '\n' + '"' * 1400 + '\ntarget\n')
        page = self.call(*self.read, "--match", "target")
        self.assertEqual(page["through"], 1)
        self.assertIn("target", self.call(*self.read, "--match", "target",
                                         "--cursor", page["next"])["text"])
        self.call(*self.read, "--page-bytes", "20", fail=True)

    def test_option_like_random_payload(self):
        # Force the rare first character instead of relying on chance.
        source = ("import runpy,secrets,sys; secrets.token_urlsafe=lambda n:'-leading'; "
                  "sys.path.insert(0,sys.argv[1]); sys.argv=sys.argv[2:]; "
                  "runpy.run_path(sys.argv[0],run_name='__main__')")
        raw = subprocess.check_output([sys.executable, "-c", source, str(CLI.parent),
                                       str(CLI), *self.read], env=self.env, cwd=self.root)
        token = json.loads(raw)["receipt"]
        self.assertEqual(token, "r-leading")
        self.assertEqual(self.call(*self.read, "--ack", token)["reused"], [[1, 3]])
