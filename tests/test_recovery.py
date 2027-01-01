"""Lossless reads, immutable baseline, checkpoint, and reset attribution tests."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1] / "plugins/token-max"
SCRIPTS = PLUGIN / "skills/token-focus/scripts"
sys.path[:0] = [str(SCRIPTS), str(PLUGIN / "meter")]
import focus_signals as signals
import focus
import focus_work
import focus_meter
import meter


class Reads(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name).resolve()
        self.env = dict(HOME=str(self.root), PATH=os.environ["PATH"], CODEX_THREAD_ID="one")
        self.source = self.root/"source"
        self.source.write_bytes("α\r\n  two  \nthree\n\nfive\nlast".encode())
        self.note = json.dumps({k:"value" for k in focus_work.FIELDS})
        self.rev = ["--revision", "r1", "--base", "b1"]
        self.ctx = self.rev + ["--context", "turn1-reset1"]

    def call(self, *args, code=0):
        c = subprocess.run([sys.executable, SCRIPTS/"focus.py", *args], input=self.note,
                           env=self.env, cwd=self.root, text=True, capture_output=True)
        self.assertEqual(c.returncode, code, c.stderr)
        self.assertNotIn("Traceback", c.stderr)
        return json.loads(c.stdout) if c.stdout else None

    def page(self, *args, key="task", code=0):
        return self.call("ranges", key, "--range", self.source, "1", "3", *args, code=code)

    def test_reuse_only_acknowledged_lines(self):
        first = self.page(*self.ctx)
        self.call("ranges", "task", *self.ctx, "--range", self.source, "4", "4")
        args = [*self.ctx, "--range", self.source, "2", "6"]
        partial = self.page(*args, "--reuse", first["receipt"])
        self.assertFalse(partial["shadow_only"])
        self.assertEqual(partial["reused"][0]["spans"], [[1, 3]])
        self.assertEqual(partial["files"][0]["displayed"], [[4, 6]])
        again = self.page(*args, "--reuse", partial["receipt"])
        self.assertEqual(again["files"], [])
        self.assertEqual(again["reused"][0]["spans"], [[1, 6]])
        self.assertEqual(len(self.page(*args)["files"][0]["rows"]), 6)

    def test_reuse_fails_closed(self):
        receipt = self.page(*self.ctx)["receipt"]
        for args in (self.rev, [*self.ctx, "--context", "new"], [*self.ctx, "--base", "new"],
                     [*self.ctx, "--reviewer", "other"], [*self.ctx, "--revision", "other"]):
            self.page(*args, "--reuse", receipt, code=2)
        self.page(*self.ctx, "--reuse", receipt, key="other", code=2)
        self.source.write_text("changed\n2\n3\n")
        self.page(*self.ctx, "--reuse", receipt, code=2)
        self.assertEqual(self.page(*self.ctx)["files"][0]["rows"][0][1], "changed\n")

    def test_resume_revokes_receipts_and_retains_pending(self):
        first = self.page(*self.ctx)
        self.call("checkpoint", "task", *self.rev, "--file", self.source)
        note = self.call("resume", "task", *self.rev, "--brief")
        self.assertTrue(all(note[k] == "value" for k in focus_work.FIELDS))
        self.assertEqual(note["sources"]["files"],
                         [dict(path=str(self.source), pending=[], state="same_bytes")])
        self.page(*self.ctx, "--reuse", first["receipt"], code=2)

    def test_compact_revalidates_and_revokes(self):
        self.page(*self.ctx)
        self.call("read", self.source, *self.ctx)
        self.call("checkpoint", "task", *self.rev, "--file", self.source)
        note = self.call("resume", "task", *self.rev, "--compact")
        self.assertTrue(all(note[k] == "value" for k in focus_work.FIELDS))
        self.assertNotIn("saved_scope", note["sources"])
        self.assertEqual(note["sources"]["unchanged_without_pending"], 1)
        self.assertNotIn("reused", self.call("read", self.source, *self.ctx, "--inspected"))
        self.source.unlink()
        self.assertEqual(self.call("resume", "task", *self.rev, "--compact")["sources"]["files"][0]["state"], "unavailable")
        self.assertIn("saved_scope", self.call("resume", "task", "--compact")["sources"])

    def test_lean_round_trip(self):
        fields = dict.fromkeys(focus_work.FIELDS, "Keep the independent review and all tests. " * 5)
        fields["next"] += "Check failures"
        self.note = json.dumps(fields)
        self.call("checkpoint", "task", *self.rev, "--file", self.source)
        self.source.unlink()
        note = self.call("resume", "task", *self.rev, "--lean")
        self.assertEqual(note["sources"]["files"][0]["state"], "unavailable")
        self.assertEqual(note["gates"], {"same_as": "goal"})
        for key, value in fields.items():
            item = note[key]
            self.assertEqual(value, item if isinstance(item, str) else note[item["same_as"]])
        self.assertEqual(self.call("resume", "task", *self.rev)["gates"], fields["gates"])

    def test_pending_summary(self):
        self.page(*self.ctx)
        self.call("checkpoint", "task", *self.rev, "--file", self.source)
        note = self.call("resume", "task", *self.rev, "--pending")
        self.assertTrue(all(note[k] == "value" for k in focus_work.FIELDS))
        self.assertEqual(note["sources"]["unchanged_without_pending"], 1)
        self.assertEqual(note["sources"]["files"], [])
        self.source.write_text("different")
        changed = self.call("resume", "task", *self.rev, "--pending")
        self.assertEqual(changed["sources"]["files"][0]["state"], "changed")

    def test_resume_continuation_rechecks_bytes(self):
        self.source.write_bytes(b"1234567890\n"*600)
        first = self.page(*self.ctx, "--range", self.source, "1", "600")
        self.call("checkpoint", "task", *self.rev, "--file", self.source)
        source = self.call("resume", "task", *self.rev, "--brief")["sources"]
        self.assertEqual(source["continuation"]["cursor"], first["next"])
        nxt = ["ranges", "task", *self.ctx, "--cursor", first["next"]]
        second = self.call(*nxt)
        self.assertEqual(second["files"][0]["rows"][0][0], len(first["files"][0]["rows"])+1)
        self.assertIsNone(self.call("resume", "task", *self.rev)["sources"]["continuation"])
        self.source.write_bytes(b"abcdefghij\n"*600)
        self.call(*nxt[:-1], second["next"], code=2)

    def test_reuse_paging_never_skips_unseen_text(self):
        self.source.write_bytes(b"1234567890\n"*600)
        first = self.page(*self.ctx, "--range", self.source, "300", "310")
        options = ["ranges", "task", *self.ctx, "--reuse", first["receipt"]]
        page = self.call(*options, "--range", self.source, "1", "600")
        numbers = []
        while True:
            numbers.extend(n for n, _ in page["files"][0]["rows"])
            if not page["next"]:
                break
            page = self.call(*options, "--cursor", page["next"])
        self.assertEqual(numbers, list(range(4, 300)) + list(range(311, 601)))

    def test_retry_same_cursor_with_smaller_utf8_pages(self):
        self.source.write_text("雪"*5+"\n" + "λ"*10+"\n" + "☀"*6+"\n")
        first = self.page(*self.rev, "--page-bytes", "30")
        self.assertEqual(len(first["files"][0]["rows"]), 1)
        args = [*self.rev, "--cursor", first["next"]]
        full = self.page(*args)["files"][0]["rows"]
        retry = self.page(*args, "--page-bytes", "30")
        rest = self.call("ranges", "task", *self.rev, "--cursor", retry["next"])
        self.assertEqual(retry["files"][0]["rows"] + rest["files"][0]["rows"], full)
        for limit in ("0", "2", "5001"):
            self.page(*self.rev, "--page-bytes", limit, code=2)

    def test_union_and_shadow(self):
        f = self.root/"other"
        f.write_text("important failure")
        args = [*self.ctx, "--range", self.source, "2", "4", "--range", self.source,
                "6", "6", "--range", f, "1", "1"]
        data = self.page(*args)
        row, other = data["files"]
        self.assertTrue(data["shadow_only"])
        self.assertIsNone(data["next"])
        self.assertEqual(row["displayed"], [[1, 4], [6, 6]])
        self.assertEqual(row["rows"], [[1,"α\r\n"], [2,"  two  \n"], [3,"three\n"], [4,"\n"], [6,"last"]])
        self.assertEqual(other["rows"], [[1,"important failure"]])
        self.assertEqual(row["overlap"], [])
        again = self.page(*args)["files"]
        self.assertEqual(again[0]["overlap"], row["displayed"])
        self.assertEqual(again[0]["rows"], row["rows"])
        self.assertEqual(again[1]["rows"], other["rows"])
        ledgers = list(self.root.rglob("reads-*"))
        self.assertEqual(len(ledgers), 1)
        self.assertFalse(ledgers[0].stat().st_mode & 0o077)
        self.assertNotIn("important failure", ledgers[0].read_text())
        stored = json.loads(ledgers[0].read_text())
        self.assertEqual(stored["files"][str(self.source)]["last_overlap"], row["displayed"])
        # Reconstruct all candidates from the original response without losing whitespace.
        original = dict(row["rows"])
        rebuilt = [[n, original[n]] for lo,hi in again[0]["overlap"] for n in range(lo,hi+1)]
        self.assertEqual(rebuilt,again[0]["rows"])

    def test_no_reuse_across_scopes(self):
        def overlap(*args, **kwargs):
            return self.page(*args, **kwargs)["files"][0]["overlap"]
        for args in (self.rev, self.rev):
            self.assertEqual(overlap(*args), [])
        self.assertEqual(overlap(*self.ctx), [])
        self.assertEqual(overlap(*self.ctx, key="elsewhere"), [])
        self.assertEqual(overlap(*self.ctx, "--reviewer", "other"), [])
        self.assertEqual(overlap(*self.ctx), [[1, 3]])
        for args in (["--context","turn2"], ["--revision","r2"], ["--base","b2"]):
            self.assertEqual(overlap(*self.ctx, *args), [])
        self.source.write_bytes(self.source.read_bytes()+b"\n")
        self.assertEqual(overlap(*self.ctx, "--base", "b2"), [])
        self.env["CODEX_THREAD_ID"] = "two"
        self.assertEqual(overlap(*self.ctx, "--base", "b2"), [])
        self.env["CLAUDE_CODE_SESSION_ID"] = self.env.pop("CODEX_THREAD_ID")
        self.assertEqual(overlap(*self.ctx, "--base", "b2"), [])
        del self.env["CLAUDE_CODE_SESSION_ID"]
        self.page(*self.ctx, code=2)

    def test_cursor_binds_inputs_and_checkpoint_tracks_unread_pages(self):
        self.source.write_bytes(b"0123456789  \r\n"*600)
        f = self.root/"later"
        f.write_text("later\n")
        args = [*self.ctx,"--range",self.source,"1","600","--range",f,"1","1"]
        current = self.page(*args)
        cursor = current["next"]
        shown = current["files"][0]["rows"]
        self.assertTrue(cursor)
        self.call("checkpoint", "task", *self.rev, "--file", self.source, "--file", f)
        saved = self.call("resume", "task", *self.rev)["sources"]
        self.assertTrue(saved["same_scope"])
        first, last = saved["files"]
        self.assertEqual(first["previously_displayed"], [[1,len(shown)]])
        self.assertEqual(first["pending"], [[len(shown)+1,600]])
        self.assertEqual(last["pending"], [[1,1]])
        collected = {}
        while True:
            for entry in current["files"]:
                collected.setdefault(entry["path"], []).extend(entry["rows"])
            if not current["next"]:
                break
            current = self.page(*args,"--cursor",current["next"])
        rows = collected[str(self.source)]
        self.assertEqual([n for n, _ in rows], list(range(1, 601)))
        self.assertEqual("".join(text for _, text in rows).encode(), self.source.read_bytes())
        self.assertEqual(collected[str(f)], [[1,"later\n"]])
        self.page(*args,"--cursor",cursor,"--reviewer","peer",code=2)
        self.page(*self.ctx,"--cursor",cursor,code=2)
        f.write_text("different\n")
        self.page(*args,"--cursor",cursor,code=2)

    def test_resume_invalidates_stale_evidence_and_detects_tampering(self):
        self.page(*self.ctx)
        save = self.call("checkpoint","task",*self.rev,"--file",self.source)
        self.call("resume","task",*self.rev,"--reviewer","peer",code=2)
        self.env["CODEX_THREAD_ID"] = "other"
        self.call("resume","task",*self.rev,code=2)
        self.env["CODEX_THREAD_ID"] = "one"
        def resume(*args):
            return self.call("resume","task",*args)["sources"]
        item = resume(*self.rev)["files"][0]
        self.assertEqual(item["sha256"], hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertEqual(item["previously_displayed"], [[1,3]])
        self.assertEqual(self.page(*self.ctx)["files"][0]["overlap"], [])
        for args in ([], ["--revision","r2"], [*self.rev,"--base","b2"]):
            data = resume(*args)
            self.assertFalse(data["same_scope"])
            self.assertEqual(data["files"][0]["previously_displayed"], [])
        self.source.write_text("α\n  two  \nthree\n\nfive\nlast")
        changed = resume(*self.rev)["files"][0]
        self.assertEqual((changed["state"], changed["previously_displayed"]), ("changed", []))
        self.source.unlink()
        self.assertEqual(resume(*self.rev)["files"][0]["state"], "unavailable")
        Path(save["evidence"]).write_text("{}")
        self.call("resume", "task", *self.rev, code=2)

    def test_pending_survives_other_ranges_and_resume(self):
        self.source.write_bytes(b"abcdefghij\n"*500)
        args = [*self.ctx, "--range", self.source, "1", "499"]
        page = self.page(*args)
        end = page["files"][0]["rows"][-1][0]
        self.assertLess(end,499)
        self.call("ranges","task",*self.ctx,"--range",self.source,"500","500")
        for step in range(2):
            self.call("checkpoint", "task", *self.rev, "--file", self.source)
            entry = self.call("resume", "task", *self.rev)["sources"]["files"][0]
            self.assertEqual(entry["pending"],[[end+1,499]])
            self.assertEqual(self.page(*self.ctx)["files"][0]["overlap"], [])
        self.page(*args,"--cursor",page["next"])
        self.call("checkpoint","task",*self.rev,"--file",self.source)
        pending = self.call("resume","task",*self.rev)["sources"]["files"][0]["pending"]
        self.assertTrue(not pending or pending[0][0]>end+1)

    def test_failed_stdout_never_advances_read_history(self):
        def broken_pipe(*args):
            read_fd, write_fd = os.pipe()
            os.close(read_fd)
            with os.fdopen(write_fd, "wb") as dest:
                result = subprocess.run([sys.executable, SCRIPTS/"focus.py", *args],
                                        cwd=self.root, env=self.env, stdout=dest,
                                        stderr=subprocess.PIPE, timeout=10)
            self.assertNotEqual(result.returncode, 0)

        self.source.write_bytes(b"abcdefghij\n"*500)
        args = ["ranges","task",*self.ctx,"--range",self.source,"1","500"]
        broken_pipe(*args)
        self.assertFalse(list(self.root.rglob("reads-*")))
        page = self.call(*args)
        self.assertEqual(page["files"][0]["overlap"], [])
        self.assertTrue(page["next"])
        ledger, = self.root.rglob("reads-*")
        before = ledger.read_bytes()
        next_page = [*args, "--cursor", page["next"]]
        broken_pipe(*next_page)
        self.assertEqual(ledger.read_bytes(), before)
        retried = self.call(*next_page)
        self.assertEqual(retried["files"][0]["overlap"], [])
        self.assertNotEqual(ledger.read_bytes(), before)

    def test_unbuffered_nonblocking_stdout_must_deliver_page(self):
        args = ["ranges", "task", *self.ctx, "--range", self.source, "1", "3"]
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb") as src, os.fdopen(write_fd, "wb") as dest:
            os.set_blocking(write_fd, False)
            filled = 0
            for size in (4096, 1):
                try:
                    while True:
                        filled += os.write(write_fd, b"x"*size)
                except BlockingIOError:
                    pass
            result = subprocess.run([sys.executable, "-u", SCRIPTS/"focus.py", *args],
                                    cwd=self.root, env=self.env, stdout=dest,
                                    stderr=subprocess.PIPE, timeout=10)
            dest.close()
            self.assertEqual(src.read(), b"x"*filled)
            self.assertNotEqual(result.returncode, 0)
        self.assertFalse(list(self.root.rglob("reads-*")))
        row = self.call(*args)["files"][0]
        self.assertEqual(row["overlap"], [])
        self.assertEqual(row["rows"][0], [1, "α\r\n"])

    def test_short_writes_reassemble_utf8_and_propagate_flush_failure(self):
        import io
        class Partial(io.BytesIO):
            def write(self, data):
                return super().write(data[:3])
        dest = Partial()
        with patch.object(sys, "stdout") as output:
            output.buffer = dest
            focus.emit_page({"rows": ["αβγ 😀"]})
            self.assertEqual(json.loads(dest.getvalue()), {"rows": ["αβγ 😀"]})
            with patch.object(dest, "flush", side_effect=OSError):
                with self.assertRaises(OSError):
                    focus.emit_page({})
        with patch.object(sys, "stdout", io.StringIO()) as out:
            focus.emit_page({"rows": ["αβγ"]})
            self.assertEqual(json.loads(out.getvalue()), {"rows": ["αβγ"]})

    def test_full_history_retains_low_lines_across_pages(self):
        self.source.write_bytes((b"x"*3000+b"\n")*2+b"y\n"*260)
        for first in (5, 133):
            high = [arg for n in range(first, first+128, 2)
                    for arg in ("--range", self.source, str(n), str(n))]
            self.call("ranges", "task", *self.ctx, *high)
        args = ["ranges", "task", *self.ctx, "--range", self.source, "1", "2"]
        page = self.call(*args)
        self.assertTrue(page["next"])
        second = self.call(*args, "--cursor", page["next"])
        self.assertIsNone(second["next"])
        self.assertEqual(self.call(*args)["files"][0]["overlap"], [[1,1]])
        self.call("checkpoint", "task", *self.rev, "--file", self.source)
        entry = self.call("resume", "task", *self.rev)["sources"]["files"][0]
        self.assertEqual(entry["pending"], [])
        self.assertEqual(entry["previously_displayed"][0], [1,2])
        self.assertEqual(len(entry["previously_displayed"]), 128)

    def test_legacy_client_resume_rejects_tracked_notes(self):
        for name in ("CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID", "CODEX_THREAD_ID"):
            self.env = dict(HOME=str(self.root), PATH=os.environ["PATH"], **{name:"legacy"})
            key = "old-"+name
            identity = json.dumps(["legacy",str(self.root),key]).encode()
            folder = self.root/".local/share/token-max-focus/work"/hashlib.sha256(identity).hexdigest()
            folder.mkdir(parents=True)
            pointer = folder/"checkpoint"
            pointer.write_text(focus_work.snapshot(folder,self.note.encode()).name)
            self.assertEqual(self.call("resume",key),json.loads(self.note))
            alien = json.dumps(dict(json.loads(self.note),sources={})).encode()
            pointer.write_text(focus_work.snapshot(folder,alien).name)
            self.call("resume",key,code=2)
            self.call("checkpoint",key,*self.rev,"--file",self.source)
            self.assertTrue(self.call("resume",key,*self.rev)["sources"]["same_scope"])
            self.call("resume",key,"--reviewer","peer",code=2)

    def test_bad_inputs_fail_visibly(self):
        self.page(code=2)
        self.page(*self.ctx, key=" ", code=2)
        self.page(*self.ctx, "--cursor", "bad", code=2)
        self.page(*self.ctx, "--range", self.source, "3", "2", code=2)
        self.page(*self.ctx, "--range", self.source, "0", "3", code=2)
        self.page(*self.ctx, "--range", self.source, "3", "7", code=2)
        self.call("checkpoint","task","--file",self.source,code=2)
        self.call("compare", self.source,self.source,code=2)
        for invalid in (b"x"*5001+b"\n2\n3", b"\xff\n2\n3", b"\x00\n2\n3", b"x\n"*524289):
            self.source.write_bytes(invalid)
            self.page(*self.ctx, code=2)

    def test_fixed_baseline_and_lossless_edits(self):
        original = self.source.read_bytes()
        variants = [original, original.replace(b"two",b"failed"), original+b"  \n",
                    b"", original.replace(b"\r", b""), b"new\n"*3000]
        files = [self.root/str(i) for i in range(len(variants))]
        for path, data in zip(files, variants):
            path.write_bytes(data)
        result = self.call("compare",self.source,*files)
        self.source.write_text("overwritten")
        self.assertEqual(Path(result["evidence"]).read_bytes(), original)
        self.assertEqual(len(result["variants"]), len(files))
        self.assertIn("failed",result["variants"][1]["preview"])
        self.assertTrue(result["variants"][-1]["truncated"])
        for item, data in zip(result["variants"], variants):
            self.assertEqual(Path(item["evidence"]).read_bytes(),data)
            self.assertEqual(item["same_bytes"],data == original)
            if item["same_bytes"]:
                continue
            lines = original.decode().splitlines(keepends=True)
            edits = Path(item["diff"]).read_text().split("\n")
            for edit in reversed(list(map(json.loads,filter(None,edits)))):
                i,j = edit["start"], edit["stop"]
                self.assertEqual(lines[i:j],edit["removed"])
                lines[i:j] = edit["lines"]
            self.assertEqual("".join(lines).encode(),data)
        self.assertEqual(files[0].read_bytes(),original)


def reset(rid="one"):
    return {"compaction_response_id":rid, "latest_token_usage_record":{
        "response_id":rid, "usage":{"input_tokens":100,"cached_input_tokens":60,"output_tokens":12}}}


def request(count, size=100000):
    usage = dict(input_tokens=size,cached_input_tokens=2,output_tokens=1)
    return dict(type="token_count", info=dict(total_token_usage=dict(usage,total_tokens=count),
                                              last_token_usage=usage))


class Signals(unittest.TestCase):
    def test_restore_markers_preserve_request_identity_and_pending_recovery(self):
        state = {}
        empty = dict(input_tokens=0, cached_input_tokens=0, output_tokens=0, total_tokens=28000)
        marker = dict(type="token_count", info=dict(total_token_usage=empty, last_token_usage=empty))
        signals.observe(state, 1, "event_msg", marker)
        self.assertEqual(signals.summarize(state, 1)[3], 0)
        signals.observe(state, 2, "event_msg", request(42))
        signals.compacted(state, 3, reset())
        for t, event in enumerate([marker, marker, request(42)], 4):
            signals.observe(state, t, "event_msg", event)
        self.assertEqual(signals.recovery(state, 6)["first_count"], 0)
        self.assertEqual(signals.summarize(state, 6)[3], 1)
        signals.observe(state, 7, "event_msg", request(28000, 60))
        self.assertEqual(signals.recovery(state, 7)["first"], 58)
        self.assertEqual(signals.recovery(state, 7)["second_count"], 0)

    def test_cached_only_and_output_only_requests_survive_empty_markers(self):
        state = {"pending": ["cell", 12, 8]}
        for count, (inputs, cached, outputs) in enumerate([(0, 0, 0), (50, 50, 0), (0, 0, 5)], 1):
            last = dict(input_tokens=inputs, cached_input_tokens=cached, output_tokens=outputs)
            event = dict(type="token_count", info=dict(total_token_usage=dict(total_tokens=count),
                                                       last_token_usage=last))
            signals.observe(state, count, "event_msg", event)
            signals.wait_event(state, "token_count", event)
            self.assertEqual(state["pending"][1:], [[12, 8], [0, 0], [0, 5]][count - 1])
        self.assertEqual(signals.summarize(state, 3)[3], 2)

    def test_idle_reset_expires_without_rearming_the_reminder(self):
        for sweep in (False, True):
            with self.subTest(sweep=sweep):
                state = {}
                signals.observe(state, 8, "event_msg", request(1))
                signals.compacted(state, 10, reset())
                window = state["window"]
                if sweep:
                    signals.expire(state, 4010)
                signals.observe(state, 4011, "event_msg", request(1))
                signals.observe(state, 4012, "event_msg", request(2, 200))
                signals.observe(state, 4013, "event_msg", request(3, 300))
                self.assertFalse(any(signals.recovery(state, 4014).values()))
                self.assertEqual(signals.summarize(state, 4014)[3:5], [2, 0])
                self.assertEqual(state["window"], window)
                self.assertEqual(state["current"], [4013, 300])

    def test_pending_second_request_at_hour_boundary(self):
        state = {}
        line = "same output " * 5
        signals.output(state, 60, line)
        signals.compacted(state, 60, reset())
        signals.request(state, 3659, 15, 40)
        signals.output(state, 3660, line)
        signals.request(state, 3660, 32, 50)
        detail = signals.recovery(state, 3660)
        self.assertEqual((detail["first"], detail["second_count"], detail["cross"]), (15, 0, 0))
        signals.compacted(state, 3661, reset("new"))
        signals.request(state, 3662, 75, 100)
        signals.request(state, 3663, 61, 120)
        detail = signals.recovery(state, 3663)
        self.assertEqual((detail["first"], detail["second"]), (90, 61))

    def test_cold_start_and_in_flight_events(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(meter,"B",Path(tmp)):
            d = meter.connect()
            self.addCleanup(d.close)
            f = Path(tmp)/"session.jsonl"
            now = int(time.time())-10
            def record(t,kind,payload):
                ts = datetime.datetime.fromtimestamp(t,datetime.timezone.utc).isoformat()
                return json.dumps(dict(timestamp=ts,type=kind,payload=payload))+"\n"
            f.write_text(record(now-3700,"event_msg",request(101,100))+
                         record(now+1,"compacted",reset())+
                         record(now+2,"event_msg",request(101,100)))
            state = {}
            with d:
                meter.logs(d,f,"Codex",state,now-3600,observed_at=now)
            with f.open("a") as out:
                out.write(record(now+3,"event_msg",request(200,180)))
            with d:
                meter.logs(d,f,"Codex",state,now-3600,observed_at=now+4)
            raw, = d.execute("select data from focus_health").fetchone()
            health = json.loads(raw)
            result = signals.recovery(health, now+4)
            self.assertEqual((result["resets"],result["first"],result["second_count"]), (1,178,0))
            self.assertEqual(signals.summarize(health,now+4)[3],1)
            state = {}
            signals.observe(state,now,"event_msg",request(101,100),previous=[100,2,1])
            self.assertFalse(signals.summarize(state,now)[3])

    def test_separate_streams_and_no_false_summary(self):
        state = {}
        signals.observe(state,10,"event_msg",request(1))
        signals.observe(state,11,"compacted",reset())
        signals.observe(state,11,"event_msg",request(1))
        signals.observe(state,11,"event_msg",request(2,30))
        signals.observe(state,12,"compacted",reset())
        signals.observe(state,13,"event_msg",request(3,50))
        signals.observe(state,13,"event_msg",request(4,70))
        signals.observe(state,14,"compacted",dict(reset("two"),compaction_response_id="wrong"))
        signals.observe(state,15,"compacted",{})
        detail = signals.recovery(state,16)
        self.assertEqual((detail["resets"],detail["summaries"]), (3,1))
        self.assertEqual((detail["summary_input"],detail["summary_output"]), (40,12))
        self.assertEqual((detail["first"],detail["second"]), (28,48))
        self.assertEqual((detail["first_count"],detail["second_count"]), (1,1))
        self.assertEqual(signals.summarize(state,16)[3:5],[4,76])
        self.assertNotIn("current",state)
        self.assertFalse(any(signals.recovery(state,4000).values()))

    def test_overlap_and_early_subset(self):
        state = {}
        a,b = "sensitive "*6,"different "*6
        signals.output(state,1,a+"\n"+b)
        signals.compacted(state,2,reset())
        signals.output(state,301,[dict(text=a)])
        signals.output(state,301,a)
        signals.output(state,302,"Warning: truncated output\n"+b)
        result = signals.recovery(state,302)
        self.assertEqual(result["cross"],len(a.strip())+len(b.strip()))
        self.assertEqual(result["early"],len(a.strip()))
        self.assertEqual(result["truncated"],1)
        self.assertEqual(result["truncated_repeated"],len(b.strip()))
        self.assertEqual(signals.summarize(state,302)[1], result["cross"]+len(a.strip()))
        self.assertNotIn("sensitive", json.dumps(state))
        self.assertNotIn("response_id", json.dumps(state))

    def test_truncated_repetition_is_a_subset_across_all_parts(self):
        state = {"detail": {"0": {"truncated": 1}}}
        line = "private text " * 6
        marker = "Warning: truncated output"
        signals.output(state, 1, line + "\n" + line)
        signals.output(state, 2, [dict(text=line), dict(text=marker), dict(text=marker)])
        signals.output(state, 3, line)
        signals.output(state, 4, marker + "\n" + "unique " * 8)
        detail = signals.recovery(state, 5)
        self.assertEqual((detail["truncated_measured"], detail["truncated"]), (2, 3))
        self.assertEqual(detail["truncated_repeated"], len(line.strip()))
        self.assertEqual(signals.summarize(state, 5)[1], 2 * len(line.strip()))
        self.assertNotIn("private text", json.dumps(state))
        self.assertFalse(any(signals.recovery(state, 3660).values()))

    def test_installed_meter_thread_freshness_window_and_accounting(self):
        sid = "00000000-0000-0000-0000-000000000001"
        now = int(time.time())
        with tempfile.TemporaryDirectory() as tmp, patch.object(meter,"B",Path(tmp)), \
             patch.dict(os.environ, {"CODEX_THREAD_ID":sid},clear=True):
            d = meter.connect()
            self.addCleanup(d.close)
            f = Path(tmp)/(sid+".jsonl")
            state = {}
            def append(t, kind, payload):
                stamp = datetime.datetime.fromtimestamp(t,datetime.timezone.utc).isoformat()
                with f.open("a") as out:
                    out.write(json.dumps(dict(timestamp=stamp,type=kind,payload=payload))+"\n")
                with d:
                    meter.logs(d,f,"Codex",state,now-3600,observed_at=now)
            append(now-400,"event_msg",request(1))
            self.assertIsNone(focus_meter.checkpoint_hint())
            append(now-2,"event_msg",request(2,100010))
            with patch.dict(os.environ, {"CODEX_THREAD_ID":"other"}):
                self.assertIsNone(focus_meter.checkpoint_hint())
                self.assertNotIn("After reset",focus_meter.status())
            self.assertIn("100k",focus_meter.checkpoint_hint())
            self.assertIsNone(focus_meter.checkpoint_hint())
            before = meter.totals(d,0)
            append(now-1,"compacted",reset())
            self.assertEqual(before,meter.totals(d,0))
            self.assertIsNone(focus_meter.checkpoint_hint())
            append(now,"event_msg",request(3,100020))
            self.assertIn("100k",focus_meter.checkpoint_hint())
            self.assertIsNone(focus_meter.checkpoint_hint())
            self.assertIn("1/1 matched",focus_meter.status())
            self.assertIn("first 100,018 fresh (1)",focus_meter.status())
            before_output = meter.totals(d,0)
            for output in ["x" * 50, "Warning: truncated output\n" + "x" * 50]:
                append(now,"response_item",dict(type="function_call_output", output=output))
            self.assertIn("50 in truncated results (1/1 measured)", focus_meter.status())
            self.assertEqual(meter.totals(d,0),before_output)
            with d:
                d.execute("drop table focus_health")
            self.assertIsNone(focus_meter.checkpoint_hint())
            self.assertIn("Past hour",focus_meter.status())
            with patch.object(meter,"_focus_module",side_effect=ImportError):
                append(now,"event_msg",request(4,100030))
            self.assertGreater(meter.totals(d,0)[0],before[0])


if __name__ == "__main__":
    unittest.main()
