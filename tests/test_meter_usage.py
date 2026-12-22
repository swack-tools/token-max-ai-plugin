import subprocess
import sys
import unittest
from pathlib import Path


class MeterUsageTests(unittest.TestCase):
    def test_codex_shared_counters(self):
        # Isolate the meter's private file-creation mask and database from the test runner.
        subprocess.run([sys.executable, "-c", """
import json, tempfile, meter
from pathlib import Path

def record(n, response, step=None, ts='2026-01-01T12:00:00Z'):
    total = dict(input_tokens=n, cached_input_tokens=n//2, output_tokens=n//10)
    last = total if step is None else dict(input_tokens=step, cached_input_tokens=step//2, output_tokens=step//10)
    if response:
        kind = 'token_usage_record'
        payload = dict(thread_token_usage=total, usage=last, response_id=str(n))
    else:
        kind = 'event_msg'
        payload = dict(type='token_count', info=dict(total_token_usage=total, last_token_usage=last))
    return json.dumps(dict(timestamp=ts, type=kind, payload=payload)) + chr(10)

for first in [True, False]:
    with tempfile.TemporaryDirectory() as tmp:
        meter.B = Path(tmp)
        d = meter.connect()
        path = meter.B / 'test.jsonl'
        state = {}
        path.write_text(record(100, first))
        meter.logs(d, path, 'Codex', state, 0)
        assert meter.totals(d, 0) == (100, 50, 10)
        with path.open('a') as stream:
            stream.write(record(300, True, step=200)*2 + record(300, False, step=200))
        meter.logs(d, path, 'Codex', state, 0)
        assert meter.totals(d, 0) == (300, 150, 30)
        assert d.execute('select count(*) from usage').fetchone()[0] == 2
        d.close()

# Diverged cumulative streams (thread_token_usage +3.6M ahead of total_token_usage)
# must not produce sawtooth phantom deltas.
with tempfile.TemporaryDirectory() as tmp:
    meter.B = Path(tmp)
    d = meter.connect()
    path = meter.B / 'diverged.jsonl'
    state = {}
    offset = 3_600_000
    lines = [
        record(offset + 1_000, True, step=1_000, ts='2026-01-01T12:00:00Z'),
        record(1_000, False, step=1_000, ts='2026-01-01T12:00:01Z'),
        record(offset + 1_500, True, step=500, ts='2026-01-01T12:00:05Z'),
        record(1_500, False, step=500, ts='2026-01-01T12:00:05Z'),
        record(offset + 2_100, True, step=600, ts='2026-01-01T12:00:10Z'),
        record(2_100, False, step=600, ts='2026-01-01T12:00:10Z'),
    ]
    path.write_text(''.join(lines))
    meter.logs(d, path, 'Codex', state, 0)
    assert meter.totals(d, 0) == (2_100, 1_050, 210), meter.totals(d, 0)
    assert d.execute('select count(*) from usage').fetchone()[0] == 3
    d.close()

# Overlapping cumulative delta when one stream skips an intermediate turn
# must reconcile using usage recorded by the other stream.
with tempfile.TemporaryDirectory() as tmp:
    meter.B = Path(tmp)
    d = meter.connect()
    path = meter.B / 'skipped.jsonl'
    state = {}
    lines = [
        record(100, True, step=100, ts='2026-01-01T12:00:00Z'),
        record(100, False, step=100, ts='2026-01-01T12:00:00Z'),
        record(200, False, step=100, ts='2026-01-01T12:00:10Z'),
        record(300, True, step=100, ts='2026-01-01T12:00:20Z'),
        record(300, False, step=100, ts='2026-01-01T12:00:20Z'),
    ]
    path.write_text(''.join(lines))
    meter.logs(d, path, 'Codex', state, 0)
    assert meter.totals(d, 0) == (300, 150, 30), meter.totals(d, 0)
    assert d.execute('select count(*) from usage').fetchone()[0] == 3
    d.close()

# When an intermediate turn is missing from BOTH streams, retain the cumulative delta.
with tempfile.TemporaryDirectory() as tmp:
    meter.B = Path(tmp)
    d = meter.connect()
    path = meter.B / 'both_skipped.jsonl'
    state = {}
    lines = [
        record(100, False, step=100, ts='2026-01-01T12:00:00Z'),
        record(300, False, step=100, ts='2026-01-01T12:00:20Z'),
    ]
    path.write_text(''.join(lines))
    meter.logs(d, path, 'Codex', state, 0)
    assert meter.totals(d, 0) == (300, 150, 30), meter.totals(d, 0)
    assert d.execute('select count(*) from usage').fetchone()[0] == 2
    d.close()
"""], cwd=Path(__file__).resolve().parents[1]/'plugins/token-max/meter', check=True)

    def test_log_derived_bounded_savings_dedup_and_privacy(self):
        subprocess.run([sys.executable, "-c", """
import datetime, json, tempfile, meter
from pathlib import Path

class DummyEnc:
    def encode_ordinary(self, text):
        return text.split()

meter.encoder = lambda: DummyEnc()

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    meter.B = root
    d = meter.connect()
    target = root / 'sample_source.py'
    target.write_text(''.join(f'line_{i} alpha beta gamma delta\\n' for i in range(1, 101)))
    t0 = 1797900000
    def iso(ts):
        return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat().replace('+00:00', 'Z')

    # Codex log: bounded sed slice, repeat head slice (ref dedup), cat+sed (excluded),
    # scoped rg, truncation fallback, and already-attributed wrapper output (no double-count).
    wrapper_line = '{"start":1,"through":5,"lines":100,"text":"wrapper reply"}'
    sid = meter.key(('Codex', '11111111-1111-1111-1111-111111111111'))
    cur = d.execute('insert into pairs values(?,?,?,?,?,?,?,?)', (t0, 'focus-read', 'other', meter.key((sid, 'wrap')), 500, 10, 0, 1))
    d.execute('insert into attribution values(?,?,?,?)', (cur.lastrowid, 'Codex', sid, meter.key(wrapper_line)))

    codex_log = root / 'rollout-11111111-1111-1111-1111-111111111111.jsonl'
    rows = [
        {'timestamp': iso(t0), 'type': 'turn_context', 'payload': {'cwd': str(root), 'model': 'gpt-test'}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'c1', 'name': 'exec', 'arguments': "sed -n '1,5p' sample_source.py"}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'c1', 'output': 'ok'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'c2', 'name': 'exec', 'arguments': 'head -n 5 sample_source.py'}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'c2', 'output': 'ok'}},
        {'timestamp': iso(t0 + 5), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'c3', 'name': 'exec', 'arguments': 'cat sample_source.py; tail -n 5 sample_source.py'}},
        {'timestamp': iso(t0 + 6), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'c3', 'output': 'full body'}},
        {'timestamp': iso(t0 + 7), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'c4', 'name': 'exec', 'arguments': 'rg line_50 sample_source.py'}},
        {'timestamp': iso(t0 + 8), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'c4', 'output': 'sample_source.py:50:line_50 alpha'}},
        {'timestamp': iso(t0 + 9), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'c5', 'name': 'exec', 'arguments': 'echo big'}},
        {'timestamp': iso(t0 + 10), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'c5', 'output': '{"original_token_count":200,"output":"Warning: truncated output one two three"}'}},
        {'timestamp': iso(t0 + 11), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'c6', 'name': 'exec', 'arguments': "sed -n '1,5p' sample_source.py"}},
        {'timestamp': iso(t0 + 12), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'c6', 'output': wrapper_line}},
    ]
    codex_log.write_text(''.join(json.dumps(r) + chr(10) for r in rows))
    st = {}
    meter.logs(d, codex_log, 'Codex', st, t0 - 10)
    # Re-scan from 0 must be idempotent.
    meter.logs(d, codex_log, 'Codex', {}, t0 - 10, emit_usage=False)

    got = d.execute("select op, full, sent, paged from pairs where rowid > 1 order by rowid").fetchall()
    # c1 sed: full=500, sent=25, paged=0
    # c2 head: same file within 15m -> full=0, sent=25, paged=1
    # c3 cat+tail: excluded -> no pair
    # c4 rg: same file within 15m -> full=0, sent=2, paged=1
    # c5 truncation: orig=200, sent=6, paged=0
    # c6 wrapper digest already exists -> skipped
    assert got == [
        ('focus-read', 500, 25, 0),
        ('focus-read', 0, 25, 1),
        ('focus-search', 0, 2, 1),
        ('focus-read', 200, 6, 0),
    ], got

    # Claude log: bounded Read (offset/limit) and Bash slice on a second file.
    other = root / 'second_file.py'
    other.write_text(''.join(f'row_{i} one two three four\\n' for i in range(1, 51)))
    claude_log = root / 'claude-22222222-2222-2222-2222-222222222222.jsonl'
    crows = [
        {'timestamp': iso(t0), 'type': 'assistant', 'cwd': str(root), 'message': {'id': 'm1', 'model': 'claude-test', 'usage': {'input_tokens': 100, 'cache_read_input_tokens': 0, 'output_tokens': 20}, 'content': [{'type': 'tool_use', 'id': 'u1', 'name': 'Read', 'input': {'file_path': str(other), 'offset': 1, 'limit': 5}}]}},
        {'timestamp': iso(t0 + 1), 'type': 'user', 'cwd': str(root), 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'u1', 'content': 'one two three'}]}},
        {'timestamp': iso(t0 + 2), 'type': 'assistant', 'cwd': str(root), 'message': {'id': 'm2', 'model': 'claude-test', 'usage': {'input_tokens': 120, 'cache_read_input_tokens': 50, 'output_tokens': 10}, 'content': [{'type': 'tool_use', 'id': 'u2', 'name': 'Bash', 'input': {'command': 'head -n 3 second_file.py'}}]}},
        {'timestamp': iso(t0 + 3), 'type': 'user', 'cwd': str(root), 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'u2', 'content': 'row_1 one two three four'}]}},
    ]
    claude_log.write_text(''.join(json.dumps(r) + chr(10) for r in crows))
    cst = {}
    meter.logs(d, claude_log, 'Claude', cst, t0 - 10)
    cgot = d.execute("select op, full, sent, paged from pairs join attribution on pair=pairs.rowid where client='Claude' order by pairs.rowid").fetchall()
    assert cgot == [('focus-read', 250, 3, 0), ('focus-read', 0, 15, 1)], cgot

    # Privacy invariant: state rows must never store file paths, filenames, or commands.
    meter.put(d, 'codex-state', st)
    meter.put(d, 'claude-state', cst)

    # Multi-file rg dedup + session_meta cwd + JSON exec_command arguments + unwrapped prkit read/page.
    import os
    prkit_home = root / 'prkit_state'
    pages_dir = prkit_home / 'pages'
    pages_dir.mkdir(parents=True)
    h = 'a' * 64
    (pages_dir / h).write_text(''.join(f'{i} prkit log line {i}\\n' for i in range(1, 21)))
    file_a = root / 'multi_a.py'
    file_b = root / 'multi_b.py'
    third = root / 'third.py'
    file_a.write_text(''.join(f'a_{i} w1 w2 w3\\n' for i in range(1, 41)))
    file_b.write_text(''.join(f'b_{i} w1 w2 w3\\n' for i in range(1, 31)))
    third.write_text(''.join(f't_{i} w1 w2\\n' for i in range(1, 21)))
    os.environ['PRKIT_HOME'] = str(prkit_home)
    p0_reply = json.dumps({'handle': '@' + h, 'offset': 0, 'next': 50, 'bytes': 100})
    p1_reply = json.dumps({'handle': '@' + h, 'offset': 50, 'next': None, 'bytes': 100})
    ext_log = root / 'rollout-33333333-3333-3333-3333-333333333333.jsonl'
    erows = [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'm1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'rg w1 multi_a.py multi_b.py'})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'm1', 'output': 'multi_a.py:1:a_1 w1'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'm2', 'name': 'exec_command', 'arguments': json.dumps({'cmd': "sed -n '1,3p' multi_b.py"})}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'm2', 'output': 'b_1'}},
        {'timestamp': iso(t0 + 5), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'm3', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'head -n 4 third.py\\ntail -n 2 third.py'})}},
        {'timestamp': iso(t0 + 6), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'm3', 'output': 't'}},
        {'timestamp': iso(t0 + 7), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'm4', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'prkit read build.log'})}},
        {'timestamp': iso(t0 + 8), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'm4', 'output': p0_reply}},
        {'timestamp': iso(t0 + 9), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'm5', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'prkit read @' + h + ' --offset 50'})}},
        {'timestamp': iso(t0 + 10), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'm5', 'output': p1_reply}},
    ]
    ext_log.write_text(''.join(json.dumps(r) + chr(10) for r in erows))
    est = {}
    meter.logs(d, ext_log, 'Codex', est, t0 - 10)
    meter.put(d, 'ext-state', est)
    esid = meter.key(('Codex', '33333333-3333-3333-3333-333333333333'))
    egot = d.execute('select op, full, sent, paged from pairs join attribution on pair=pairs.rowid where sid=? order by pairs.rowid', (esid,)).fetchall()
    # m1 rg on multi_a (160) + multi_b (120) -> 2 focus-search rows, m2 sed on multi_b -> deduped (0, 12, 1),
    # m3 head+tail on third (60) -> (60, 12, 0) then (0, 6, 1), m4 prkit read (80, 8, 1), m5 prkit page (0, 8, 0).
    assert egot == [
        ('focus-search', 160, 2, 0),
        ('focus-search', 120, 0, 0),
        ('focus-read', 0, 12, 1),
        ('focus-read', 60, 12, 0),
        ('focus-read', 0, 6, 1),
        ('read', 80, 8, 1),
        ('page', 0, 8, 0),
    ], egot

    d.commit()
    blob = ' '.join(r[0] for r in d.execute('select data from state').fetchall())
    for forbidden in ('sample_source.py', 'second_file.py', 'multi_a.py', 'multi_b.py', 'third.py', str(root), 'sed -n', 'head -n', 'rg line_50', 'rg w1'):
        assert forbidden not in blob, (forbidden, blob)

    # Replaying after file modification must not duplicate an already-recorded historical call.
    before_replay = d.execute('select count(*) from pairs').fetchone()[0]
    with target.open('a') as fh:
        fh.write('appended line extra tokens\\n')
    meter.logs(d, codex_log, 'Codex', {}, t0 - 10, emit_usage=False)
    after_replay = d.execute('select count(*) from pairs').fetchone()[0]
    assert after_replay == before_replay, (before_replay, after_replay)

    # Full search output above 2,500 tokens must not be capped at 2,500.
    big = root / 'big_search.py'
    big_txt = 'match ' * 3000
    big.write_text(big_txt)
    big_log = root / 'rollout-44444444-4444-4444-4444-444444444444.jsonl'
    brows = [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'big1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'rg match big_search.py'})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'big1', 'output': big_txt}},
    ]
    big_log.write_text(''.join(json.dumps(r) + chr(10) for r in brows))
    meter.logs(d, big_log, 'Codex', {}, t0 - 10, emit_usage=False)
    bsid = meter.key(('Codex', '44444444-4444-4444-4444-444444444444'))
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (bsid,)).fetchone()[0] == 0

    # Long-running Antigravity step (>5m old) stays in pending_steps and is recorded once complete.
    import sqlite3
    def enc_varint(n):
        out = bytearray()
        while True:
            b = n & 0x7f
            n >>= 7
            if n:
                out.append(b | 0x80)
            else:
                out.append(b)
                return bytes(out)
    def pf(num, val):
        if isinstance(val, int):
            return enc_varint((num << 3) | 0) + enc_varint(val)
        return enc_varint((num << 3) | 2) + enc_varint(len(val)) + val
    def make_step(status, emitted=None, full_term=None):
        f5 = pf(1, pf(1, t0)) + pf(4, pf(2, b'run_command') + pf(3, json.dumps({'CommandLine': 'echo hi'}).encode()))
        info = pf(5, status)
        if full_term is not None:
            info += pf(6, b'terminal') + pf(10, pf(3, pf(4, full_term)))
        f140_2 = pf(3, info)
        if emitted is not None:
            f140_2 = pf(1, emitted) + f140_2
        return pf(5, f5) + pf(140, pf(2, f140_2))
    ag_db = root / 'ag_pending.db'
    adb = sqlite3.connect(ag_db)
    adb.execute('create table gen_metadata (idx integer primary key, data blob)')
    adb.execute('create table steps (idx integer primary key, step_type integer, step_payload blob)')
    adb.execute('insert into steps values (1, 132, ?)', (make_step(b'Running'),))
    adb.commit()
    ag_state = {}
    meter.ag(d, ag_db, ag_state, t0 - 10, t0 + 400)
    assert ag_state.get('pending_steps') == [1], ag_state
    trunc_msg = b"The tool's output was truncated to a short preview"
    full_msg = ('token ' * 100).encode()
    adb.execute('update steps set step_payload=? where idx=1', (make_step(b'Done', trunc_msg, full_msg),))
    adb.commit()
    adb.close()
    meter.ag(d, ag_db, ag_state, t0 - 10, t0 + 405)
    assert 'pending_steps' not in ag_state, ag_state
    asid = meter.key(('Antigravity', ag_db.stem))
    agot = d.execute('select op, full, sent from pairs join attribution on pair=pairs.rowid where sid=?', (asid,)).fetchall()
    assert agot == [('focus-read', 100, 9)], agot

    # quiet-monitor output over 80 tokens must record the full emitted count (no 80-token cap).
    qdir = root / '.codex' / 'quiet-logs' / 'run1'
    qdir.mkdir(parents=True)
    (qdir / '1.out').write_text('logword ' * 1000)
    q_out = f'logs={qdir} ' + ('preview ' * 120)
    q_log = root / 'rollout-55555555-5555-5555-5555-555555555555.jsonl'
    q_log.write_text(''.join(json.dumps(r) + chr(10) for r in [
        {'timestamp': iso(t0), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'q1', 'output': q_out}},
    ]))
    meter.logs(d, q_log, 'Codex', {}, t0 - 10, emit_usage=False)
    qsid = meter.key(('Codex', '55555555-5555-5555-5555-555555555555'))
    qgot = d.execute('select op, full, sent from pairs join attribution on pair=pairs.rowid where sid=?', (qsid,)).fetchall()
    assert qgot == [('focus-read', 1000, 121)], qgot

    # Section-only prkit show calls must be excluded from automatic comparisons.
    ledger = prkit_home / 'ledger.db'
    ldb = sqlite3.connect(ledger)
    ldb.execute('create table records (id text primary key, data text)')
    ldb.execute('insert into records values (?, ?)', ('github.com/acme/repo/42', json.dumps({'pr': {'body': 'word ' * 500}})))
    ldb.commit()
    ldb.close()
    s_log = root / 'rollout-66666666-6666-6666-6666-666666666666.jsonl'
    s_log.write_text(''.join(json.dumps(r) + chr(10) for r in [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 's1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'prkit show acme/repo 42 --section checks'})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 's1', 'output': '{"total":0,"items":[]}'}},
    ]))
    meter.logs(d, s_log, 'Codex', {}, t0 - 10, emit_usage=False)
    ssid = meter.key(('Codex', '66666666-6666-6666-6666-666666666666'))
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (ssid,)).fetchone()[0] == 0

    # Antigravity wrapper reply written >5s after step start must match and avoid double-counting.
    wrap_reply = '{"ok":true,"pr":42,"state":"OPEN"}'
    cur = d.execute('insert into pairs values(?,?,?,?,?,?,?,?)', (t0 + 10, 'refresh', 'PR', None, 500, 10, 0, 1))
    d.execute('insert into attribution values(?,?,?,?)', (cur.lastrowid, None, None, meter.key(wrap_reply)))
    ag_wrap = root / 'ag_wrap.db'
    adb2 = sqlite3.connect(ag_wrap)
    adb2.execute('create table gen_metadata (idx integer primary key, data blob)')
    adb2.execute('create table steps (idx integer primary key, step_type integer, step_payload blob)')
    adb2.execute('insert into steps values (1, 132, ?)', (make_step(b'Done', wrap_reply.encode(), wrap_reply.encode()),))
    adb2.commit()
    adb2.close()
    wsid = meter.key(('Antigravity', ag_wrap.stem))
    meter.ag(d, ag_wrap, {}, t0 - 10, t0 + 20)
    assert d.execute('select client, sid from attribution where pair=?', (cur.lastrowid,)).fetchone() == ('Antigravity', wsid)
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (wsid,)).fetchone()[0] == 1

    # Mixed tm-prkit read (raw session ID ref) followed by plain prkit continuation page.
    mix_raw = '77777777-7777-7777-7777-777777777777'
    mix_sid = meter.key(('Codex', mix_raw))
    mh = 'b' * 64
    wrap_ref = meter.key((mix_raw, mh))
    d.execute('insert into pairs values(?,?,?,?,?,?,?,?)', (t0, 'read', 'CI', wrap_ref, 300, 20, 1, 1))
    mp1 = json.dumps({'handle': '@' + mh, 'offset': 20, 'next': None, 'bytes': 100})
    mix_log = root / f'rollout-{mix_raw}.jsonl'
    mix_log.write_text(''.join(json.dumps(r) + chr(10) for r in [
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'mx1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': f'prkit read @{mh} --offset 20'})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'mx1', 'output': mp1}},
    ]))
    meter.logs(d, mix_log, 'Codex', {}, t0 - 10, emit_usage=False)
    mgot = d.execute("select op, phase, full, sent from pairs where ref=? order by rowid", (wrap_ref,)).fetchall()
    assert mgot == [('read', 'CI', 300, 20), ('page', 'CI', 0, 8)], mgot

    # Shell loop repeating head must not synthesize a single slice saving.
    loop_file = root / 'loop_sample.py'
    loop_file.write_text(''.join(f'l{i} w1 w2 w3 w4\\n' for i in range(1, 101)))
    loop_log = root / 'rollout-88888888-8888-8888-8888-888888888888.jsonl'
    loop_log.write_text(''.join(json.dumps(r) + chr(10) for r in [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'lp1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'for i in 1 2 3; do head -n 10 loop_sample.py; done'})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'lp1', 'output': 'w ' * 150}},
    ]))
    meter.logs(d, loop_log, 'Codex', {}, t0 - 10, emit_usage=False)
    lsid = meter.key(('Codex', '88888888-8888-8888-8888-888888888888'))
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (lsid,)).fetchone()[0] == 0

    # Incremental pre-pass must stay bounded (cwd_off integer only, no full-prefix rescan).
    big_prefix = root / 'rollout-99999999-9999-9999-9999-999999999999.jsonl'
    pad_lines = [
        json.dumps({'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}}),
        *[json.dumps({'timestamp': iso(t0), 'type': 'note', 'payload': 'x' * 500}) for _ in range(700)],
    ]
    big_prefix.write_text(chr(10).join(pad_lines) + chr(10))
    inc_state = {}
    meter.logs(d, big_prefix, 'Codex', inc_state, t0 - 10, emit_usage=False)
    assert type(inc_state.get('cwd_off')) is int and inc_state['cwd_off'] == 0
    assert str(root) not in json.dumps(inc_state)
    with big_prefix.open('a') as fh:
        fh.write(json.dumps({'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'bp1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': "sed -n '1,3p' loop_sample.py"})}}) + chr(10))
        fh.write(json.dumps({'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'bp1', 'output': 'l1'}}) + chr(10))
    meter.logs(d, big_prefix, 'Codex', inc_state, t0 - 10, emit_usage=False)
    bpsid = meter.key(('Codex', '99999999-9999-9999-9999-999999999999'))
    bpgot = d.execute('select op, full, sent from pairs join attribution on pair=pairs.rowid where sid=?', (bpsid,)).fetchall()
    assert bpgot == [('focus-read', 500, 15)], bpgot

    # 1. Running exec_command returning session_id must be excluded (incomplete output).
    run_log = root / 'rollout-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa.jsonl'
    run_log.write_text(''.join(json.dumps(r) + chr(10) for r in [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'rn1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'rg w1 loop_sample.py'})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'rn1', 'output': '{"session_id":12345,"output":"Process running with session ID 12345"}'}},
    ]))
    meter.logs(d, run_log, 'Codex', {}, t0 - 10, emit_usage=False)
    rsid = meter.key(('Codex', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'))
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (rsid,)).fetchone()[0] == 0

    # 2. Failed unwrapped prkit refresh must not compare error text against cached ledger snapshot.
    fail_log = root / 'rollout-bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb.jsonl'
    fail_log.write_text(''.join(json.dumps(r) + chr(10) for r in [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'fl1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'prkit refresh acme/repo 42'})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'fl1', 'output': 'prkit: authentication failed'}},
    ]))
    meter.logs(d, fail_log, 'Codex', {}, t0 - 10, emit_usage=False)
    fsid = meter.key(('Codex', 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'))
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (fsid,)).fetchone()[0] == 0

    # 3. Replaying a truncated bounded read must not trigger fallback and insert a second row.
    tr_log = root / 'rollout-cccccccc-cccc-cccc-cccc-cccccccccccc.jsonl'
    tr_log.write_text(''.join(json.dumps(r) + chr(10) for r in [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'tr1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'head -n 5 loop_sample.py'})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'tr1', 'output': '{"original_token_count":50,"output":"Warning: truncated output one two"}'}},
    ]))
    meter.logs(d, tr_log, 'Codex', {}, t0 - 10, emit_usage=False)
    meter.logs(d, tr_log, 'Codex', {}, t0 - 10, emit_usage=False)
    tsid = meter.key(('Codex', 'cccccccc-cccc-cccc-cccc-cccccccccccc'))
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (tsid,)).fetchone()[0] == 1

    # 4. Non-executable tools (e.g. apply_patch) must never infer shell reads.
    patch_log = root / 'rollout-dddddddd-dddd-dddd-dddd-dddddddddddd.jsonl'
    patch_log.write_text(''.join(json.dumps(r) + chr(10) for r in [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'custom_tool_call', 'call_id': 'pt1', 'name': 'apply_patch', 'input': '*** Begin Patch\\n+head -n 5 loop_sample.py\\n*** End Patch'}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'custom_tool_call_output', 'call_id': 'pt1', 'output': 'Success'}},
    ]))
    meter.logs(d, patch_log, 'Codex', {}, t0 - 10, emit_usage=False)
    psid = meter.key(('Codex', 'dddddddd-dddd-dddd-dddd-dddddddddddd'))
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (psid,)).fetchone()[0] == 0

    # 5. Quoted command arguments and comments must never infer shell reads/searches/prkit calls.
    quote_log = root / 'rollout-eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee.jsonl'
    quote_log.write_text(''.join(json.dumps(r) + chr(10) for r in [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'qt1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': "echo 'head -n 10 loop_sample.py'"})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'qt1', 'output': 'head -n 10 loop_sample.py'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'qt2', 'name': 'exec_command', 'arguments': json.dumps({'cmd': "echo \\"sed -n '1,5p' loop_sample.py\\""})}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'qt2', 'output': "sed -n '1,5p' loop_sample.py"}},
        {'timestamp': iso(t0 + 5), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'qt3', 'name': 'exec_command', 'arguments': json.dumps({'cmd': "echo 'rg w1 loop_sample.py'"})}},
        {'timestamp': iso(t0 + 6), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'qt3', 'output': 'rg w1 loop_sample.py'}},
        {'timestamp': iso(t0 + 7), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'qt4', 'name': 'exec_command', 'arguments': json.dumps({'cmd': "echo 'prkit refresh acme/repo 42'"})}},
        {'timestamp': iso(t0 + 8), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'qt4', 'output': '{"state":"OPEN","head":"abc"}'}},
        {'timestamp': iso(t0 + 9), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'qt5', 'name': 'exec_command', 'arguments': json.dumps({'cmd': '# head -n 10 loop_sample.py\\necho ok'})}},
        {'timestamp': iso(t0 + 10), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'qt5', 'output': 'ok'}},
    ]))
    meter.logs(d, quote_log, 'Codex', {}, t0 - 10, emit_usage=False)
    qesid = meter.key(('Codex', 'eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee'))
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (qesid,)).fetchone()[0] == 0

    # 6. cd subdir resolves relative to subdir (not parent), and rg -e finds explicit pattern file.
    subdir = root / 'subdir'
    subdir.mkdir()
    (root / 'subfile.py').write_text(''.join(f'parent_{i} a b c d\\n' for i in range(1, 51)))
    (subdir / 'subfile.py').write_text(''.join(f'child_{i} a b\\n' for i in range(1, 21)))
    cd_log = root / 'rollout-ffffffff-ffff-ffff-ffff-ffffffffffff.jsonl'
    cd_log.write_text(''.join(json.dumps(r) + chr(10) for r in [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'cd1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'cd subdir && head -n 3 subfile.py'})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'cd1', 'output': 'child_1 a b'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'rg1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'rg -e w1 loop_sample.py'})}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'rg1', 'output': 'l1 w1'}},
    ]))
    meter.logs(d, cd_log, 'Codex', {}, t0 - 10, emit_usage=False)
    cdsid = meter.key(('Codex', 'ffffffff-ffff-ffff-ffff-ffffffffffff'))
    cdgot = d.execute('select op, full, sent from pairs join attribution on pair=pairs.rowid where sid=? order by pairs.rowid', (cdsid,)).fetchall()
    assert cdgot == [('focus-read', 60, 9), ('focus-search', 500, 2)], cdgot

    # 7. Finding 1: Failed Claude tool_result (is_error: true) and failed Antigravity step must not infer savings.
    err_claude = root / 'claude-12121212-1212-1212-1212-121212121212.jsonl'
    err_claude.write_text(''.join(json.dumps(r) + chr(10) for r in [
        {'timestamp': iso(t0), 'type': 'assistant', 'cwd': str(root), 'message': {'id': 'em1', 'model': 'claude-test', 'usage': {'input_tokens': 10, 'cache_read_input_tokens': 0, 'output_tokens': 5}, 'content': [
            {'type': 'tool_use', 'id': 'eu1', 'name': 'Read', 'input': {'file_path': str(other), 'offset': 1, 'limit': 5}},
            {'type': 'tool_use', 'id': 'eu2', 'name': 'Grep', 'input': {'path': str(other), 'pattern': 'row_1'}},
            {'type': 'tool_use', 'id': 'eu3', 'name': 'Bash', 'input': {'command': 'head -n 5 second_file.py'}},
        ]}},
        {'timestamp': iso(t0 + 1), 'type': 'user', 'cwd': str(root), 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'eu1', 'is_error': True, 'content': 'Permission denied'},
            {'type': 'tool_result', 'tool_use_id': 'eu2', 'is_error': True, 'content': 'Permission denied'},
            {'type': 'tool_result', 'tool_use_id': 'eu3', 'is_error': True, 'content': 'Permission denied'},
        ]}},
    ]))
    meter.logs(d, err_claude, 'Claude', {}, t0 - 10, emit_usage=False)
    ecsid = meter.key(('Claude', '12121212-1212-1212-1212-121212121212'))
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (ecsid,)).fetchone()[0] == 0

    def make_read_step(status, emitted):
        f5 = pf(1, pf(1, t0)) + pf(4, pf(2, b'read_file') + pf(3, json.dumps({'Path': str(other), 'StartLine': 1, 'EndLine': 5}).encode()))
        info = pf(5, status)
        f140_2 = pf(1, emitted) + pf(3, info)
        return pf(5, f5) + pf(140, pf(2, f140_2))
    ag_err = root / 'ag_err.db'
    adb3 = sqlite3.connect(ag_err)
    adb3.execute('create table gen_metadata (idx integer primary key, data blob)')
    adb3.execute('create table steps (idx integer primary key, step_type integer, step_payload blob)')
    adb3.execute('insert into steps values (1, 132, ?)', (make_read_step(b'Error', b'Permission denied'),))
    adb3.commit()
    adb3.close()
    meter.ag(d, ag_err, {}, t0 - 10, t0 + 10)
    aesid = meter.key(('Antigravity', ag_err.stem))
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (aesid,)).fetchone()[0] == 0

    # 8. Finding 2: Conditional branches, short-circuit operators, functions, tail +N, and stdout redirection.
    cond_log = root / 'rollout-13131313-1313-1313-1313-131313131313.jsonl'
    cond_cmds = [
        ('cd_1', 'if false; then head -n 10 loop_sample.py; fi', 'skipped'),
        ('cd_2', 'false && head -n 10 loop_sample.py; echo done', 'done'),
        ('cd_3', 'true || head -n 10 loop_sample.py', 'ok'),
        ('cd_4', 'case x in y) head -n 10 loop_sample.py ;; esac', 'ok'),
        ('cd_5', 'f() { head -n 10 loop_sample.py; }', 'ok'),
        ('cd_6', 'tail -n +1 loop_sample.py', 'l1'),
        ('cd_7', 'head -n 5 loop_sample.py > /dev/null; echo ok', 'ok'),
    ]
    cond_rows = [{'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}}]
    for i, (cid, ccmd, cout) in enumerate(cond_cmds):
        cond_rows.append({'timestamp': iso(t0 + 1 + i * 2), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': cid, 'name': 'exec_command', 'arguments': json.dumps({'cmd': ccmd})}})
        cond_rows.append({'timestamp': iso(t0 + 2 + i * 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': cid, 'output': cout}})
    cond_log.write_text(''.join(json.dumps(r) + chr(10) for r in cond_rows))
    meter.logs(d, cond_log, 'Codex', {}, t0 - 10, emit_usage=False)
    cosid = meter.key(('Codex', '13131313-1313-1313-1313-131313131313'))
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (cosid,)).fetchone()[0] == 0

    # 9. Finding 3: Preserve nested tools.exec_command workdir/cwd and reject dynamic/branching JS calls.
    js_log = root / 'rollout-14141414-1414-1414-1414-141414141414.jsonl'
    js_rows = [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'js1', 'name': 'exec', 'arguments': 'await tools.exec_command({ cmd: "head -n 3 subfile.py", workdir: "subdir" })'}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'js1', 'output': 'child_1 a b'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'js2', 'name': 'exec', 'arguments': 'await tools.exec_command({ workdir: ' + json.dumps(str(subdir)) + ', cmd: ' + json.dumps("sed -n " + chr(39) + "1,2p" + chr(39) + " subfile.py") + ' })'}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'js2', 'output': 'child_1 a b'}},
        {'timestamp': iso(t0 + 5), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'js3', 'name': 'exec', 'arguments': 'await tools.exec_command({ cmd: "head -n 3 subfile.py", workdir: targetDir })'}},
        {'timestamp': iso(t0 + 6), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'js3', 'output': 'child_1 a b'}},
        {'timestamp': iso(t0 + 7), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'js4', 'name': 'exec', 'arguments': 'if (false) { await tools.exec_command({ cmd: "head -n 3 subfile.py" }); }'}},
        {'timestamp': iso(t0 + 8), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'js4', 'output': 'skipped'}},
    ]
    js_log.write_text(''.join(json.dumps(r) + chr(10) for r in js_rows))
    meter.logs(d, js_log, 'Codex', {}, t0 - 10, emit_usage=False)
    jsid = meter.key(('Codex', '14141414-1414-1414-1414-141414141414'))
    jsgot = d.execute('select op, full, sent, paged from pairs join attribution on pair=pairs.rowid where sid=? order by pairs.rowid', (jsid,)).fetchall()
    assert jsgot == [('focus-read', 60, 9, 0), ('focus-read', 0, 6, 1)], jsgot

    # 10. Finding 4: Unwrapped prkit read preserves paged flag and feeds report() eligible-reads metric.
    import contextlib, io
    h_unp = 'c' * 64
    h_pag = 'd' * 64
    (pages_dir / h_unp).write_text(' '.join(f'u{i}' for i in range(200)))
    (pages_dir / h_pag).write_text(' '.join(f'p{i}' for i in range(3200)))
    t_elig = t0 - 1000
    pr_log = root / 'rollout-15151515-1515-1515-1515-151515151515.jsonl'
    pr_rows = [
        {'timestamp': iso(t_elig), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t_elig + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'pr1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'prkit read short.log'})}},
        {'timestamp': iso(t_elig + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'pr1', 'output': json.dumps({'handle': '@' + h_unp, 'offset': 0, 'next': None, 'bytes': 500})}},
        {'timestamp': iso(t_elig + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'pr2', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'prkit read long.log'})}},
        {'timestamp': iso(t_elig + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'pr2', 'output': json.dumps({'handle': '@' + h_pag, 'offset': 0, 'next': 100, 'bytes': 500})}},
    ]
    pr_log.write_text(''.join(json.dumps(r) + chr(10) for r in pr_rows))
    meter.logs(d, pr_log, 'Codex', {}, t_elig - 10, emit_usage=False)
    prsid = meter.key(('Codex', '15151515-1515-1515-1515-151515151515'))
    prgot = d.execute('select op, full, paged from pairs join attribution on pair=pairs.rowid where sid=? order by pairs.rowid', (prsid,)).fetchall()
    assert prgot == [('read', 200, 0), ('read', 3200, 1)], prgot
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        meter.report(d, t0, 60)
    rep_out = buf.getvalue()
    assert 'Completed 15m windows without a follow-up · 1/1 eligible reads (100.0%)' in rep_out, rep_out

    # 11. Multi-clause sed -n slices (POSIX order) + JS store()/eval(load()) workdir & incremental recovery.
    bt = chr(96)
    q = chr(39)
    sed_multi_log = root / 'rollout-16161616-1616-1616-1616-161616161616.jsonl'
    sed_multi_log.write_text(''.join(json.dumps(r) + chr(10) for r in [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'sm1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': f'sed -n {q}1,3p;10,12p{q} loop_sample.py'})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'sm1', 'output': 'l1 w1'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'sm2', 'name': 'exec_command', 'arguments': json.dumps({'cmd': f'sed -n {q}5q;1,10p{q} loop_sample.py'})}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'sm2', 'output': 'l1 w1'}},
        {'timestamp': iso(t0 + 5), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'sm3', 'name': 'exec_command', 'arguments': json.dumps({'cmd': f'sed -n {q}1,10p;5q{q} loop_sample.py'})}},
        {'timestamp': iso(t0 + 6), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'sm3', 'output': 'l1 w1'}},
    ]))
    meter.logs(d, sed_multi_log, 'Codex', {}, t0 - 10, emit_usage=False)
    smsid = meter.key(('Codex', '16161616-1616-1616-1616-161616161616'))
    smgot = d.execute('select op, full, sent, paged from pairs join attribution on pair=pairs.rowid where sid=? order by pairs.rowid', (smsid,)).fetchall()
    assert smgot == [('focus-read', 500, 30, 0), ('focus-read', 0, 20, 1), ('focus-read', 0, 25, 1)], smgot

    sub2 = root / 'sub2'
    sub2.mkdir()
    (sub2 / 'subfile.py').write_text(''.join(f'sub2_{i} x y z\\n' for i in range(1, 31)))
    (root / 'sub_root_only.py').write_text(''.join(f'r_{i} a b c d e\\n' for i in range(1, 51)))
    run_def = f'store("run", {bt}async(cmd)=>(${{load("")}})({q}cd sub2; export CARGO_BUILD_JOBS=3; {q}+cmd){bt})'
    ssh_def = f'store("run", {bt}async cmd => tools.exec_command({{cmd: {q}ssh host {q} + cmd}}){bt})'
    js_store_log = root / 'rollout-17171717-1717-1717-1717-171717171717.jsonl'
    js_store_rows = [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'st1', 'name': 'exec', 'arguments': 'store("", "async(cmd,o={})=>{let r=await tools.exec_command({cmd,max_output_tokens:1600,...o});text(r.output)}"); await eval(load(""))("head -n 3 sub_root_only.py")'}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'st1', 'output': 'r_1 a b c d e'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'st2', 'name': 'exec', 'arguments': run_def + '; await eval(load("run"))("sed -n ' + q + '1,2p;5,6p' + q + ' subfile.py")'}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'st2', 'output': 'sub2_1 x y z'}},
        {'timestamp': iso(t0 + 5), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'st3', 'name': 'exec', 'arguments': f'store("dir", "sub2"); await tools.exec_command({{ cmd: {bt}cd ${{load("dir")}} && tail -n 2 subfile.py{bt} }})'}},
        {'timestamp': iso(t0 + 6), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'st3', 'output': 'sub2_30 x y z'}},
        {'timestamp': iso(t0 + 7), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'st4', 'name': 'exec', 'arguments': 'store("both", "async cmd => tools.exec_command({cmd: ' + q + 'ssh host ' + q + ' + cmd})"); await eval(load("both"))("head -n 3 sub_root_only.py")'}},
        {'timestamp': iso(t0 + 8), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'st4', 'output': 'r_1 a b c d e'}},
        {'timestamp': iso(t0 + 9), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'st4b', 'name': 'exec', 'arguments': 'await eval(load("run"))("head -n 3 subfile.py"); ' + ssh_def + '; await eval(load("run"))("tail -n 2 subfile.py")'}},
        {'timestamp': iso(t0 + 10), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'st4b', 'output': 'sub2_1 x y z'}},
    ]
    js_store_log.write_text(''.join(json.dumps(r) + chr(10) for r in js_store_rows))
    st_store_state = {}
    meter.logs(d, js_store_log, 'Codex', st_store_state, t0 - 10, emit_usage=False)
    stsid = meter.key(('Codex', '17171717-1717-1717-1717-171717171717'))
    stgot = d.execute('select op, full, sent, paged from pairs join attribution on pair=pairs.rowid where sid=? order by pairs.rowid', (stsid,)).fetchall()
    # sub_root_only (300, 18, 0); sub2/subfile (120, 16, 0); tail sub2/subfile (0, 8, 1); ssh=0; st4b first call (0, 12, 1) and second blocked by ssh_def.
    assert stgot == [('focus-read', 300, 18, 0), ('focus-read', 120, 16, 0), ('focus-read', 0, 8, 1), ('focus-read', 0, 12, 1)], stgot
    # Redefine store("run") back to local sub2 past 150 KiB, then add >300 KiB padding so redefinition lies outside head 128 KiB and tail 256 KiB!
    with js_store_log.open('a') as fh:
        fh.write(chr(10).join(json.dumps({'timestamp': iso(t0 + 11), 'type': 'note', 'payload': 'a' * 500}) for _ in range(300)) + chr(10))
        fh.write(json.dumps({'timestamp': iso(t0 + 12), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'st5_def', 'name': 'exec', 'arguments': run_def}}) + chr(10))
        fh.write(chr(10).join(json.dumps({'timestamp': iso(t0 + 13), 'type': 'note', 'payload': 'b' * 500}) for _ in range(700)) + chr(10))
    meter.logs(d, js_store_log, 'Codex', st_store_state, t0 - 10, emit_usage=False)
    with js_store_log.open('a') as fh:
        fh.write(json.dumps({'timestamp': iso(t0 + 14), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'st5', 'name': 'exec', 'arguments': 'await eval(load("run"))("head -n 3 subfile.py")'}}) + chr(10))
        fh.write(json.dumps({'timestamp': iso(t0 + 15), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'st5', 'output': 'sub2_1 x y z'}}) + chr(10))
    meter.logs(d, js_store_log, 'Codex', st_store_state, t0 - 10, emit_usage=False)
    stgot2 = d.execute('select op, full, sent, paged from pairs join attribution on pair=pairs.rowid where sid=? order by pairs.rowid', (stsid,)).fetchall()
    assert stgot2 == [('focus-read', 300, 18, 0), ('focus-read', 120, 16, 0), ('focus-read', 0, 8, 1), ('focus-read', 0, 12, 1), ('focus-read', 0, 12, 1)], stgot2
    meter.put(d, 'js-store-state', st_store_state)
    blob2 = ' '.join(r[0] for r in d.execute('select data from state').fetchall())
    for forbidden in ('sub2', 'subfile.py', 'sub_root_only.py', 'CARGO_BUILD_JOBS', 'tools.exec_command'):
        assert forbidden not in blob2, (forbidden, blob2)

    # 12. PR #17 Round 1 Codex findings:
    # - Conditional store() mutations invalidate tracked keys.
    # - .replace() reanalyzes full runner source including workdir.
    # - Spread precedence {...opts, cmd, workdir} vs {workdir, cmd, ...opts}.
    # - Multi-file sed with q stops processing subsequent files and streams line numbers continuously.
    sed_f1 = root / 'sed_f1.py'
    sed_f2 = root / 'sed_f2.py'
    sed_f1.write_text(''.join(f'f1_{i} a b c d\\n' for i in range(1, 11)))
    sed_f2.write_text(''.join(f'f2_{i} x y z w v\\n' for i in range(1, 11)))
    p17_log = root / 'rollout-18181818-1818-1818-1818-181818181818.jsonl'
    p17_rows = [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        # Conditional store("dir2") invalidation (if / &&).
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'r1', 'name': 'exec', 'arguments': 'store("dir2", "sub2"); if (false) store("dir2", "subdir")'}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'r1', 'output': 'ok'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'r2', 'name': 'exec', 'arguments': f'await tools.exec_command({{ cmd: {bt}cd ${{load("dir2")}} && head -n 3 subfile.py{bt} }})'}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'r2', 'output': 'sub2_1 x y z'}},
        {'timestamp': iso(t0 + 5), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'r3', 'name': 'exec', 'arguments': 'store("dir3", "sub2"); false && store("dir3", "subdir")'}},
        {'timestamp': iso(t0 + 6), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'r3', 'output': 'ok'}},
        {'timestamp': iso(t0 + 7), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'r4', 'name': 'exec', 'arguments': f'await tools.exec_command({{ cmd: {bt}cd ${{load("dir3")}} && head -n 3 subfile.py{bt} }})'}},
        {'timestamp': iso(t0 + 8), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'r4', 'output': 'sub2_1 x y z'}},
        # .replace() reanalyzes full runner source including workdir override.
        {'timestamp': iso(t0 + 9), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'r5', 'name': 'exec', 'arguments': f'store("wrun", {json.dumps("async cmd => tools.exec_command({cmd, workdir: " + json.dumps(str(subdir)) + "})")})'}},
        {'timestamp': iso(t0 + 10), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'r5', 'output': 'ok'}},
        {'timestamp': iso(t0 + 11), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'r6', 'name': 'exec', 'arguments': 'store("wrun", load("wrun").replace("subdir", "sub2")); await eval(load("wrun"))("head -n 3 subfile.py")'}},
        {'timestamp': iso(t0 + 12), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'r6', 'output': 'sub2_1 x y z'}},
        # Object spread precedence: {...opts, cmd, workdir: "sub2"} ignores opts.workdir; {workdir: "sub2", cmd, ...opts} accepts opts.workdir.
        {'timestamp': iso(t0 + 13), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'r7', 'name': 'exec', 'arguments': 'store("fixed", ' + json.dumps('async (cmd, opts={}) => tools.exec_command({...opts, cmd, workdir: "sub2"})') + '); await eval(load("fixed"))("head -n 2 subfile.py", {workdir: "subdir"})'}},
        {'timestamp': iso(t0 + 14), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'r7', 'output': 'sub2_1 x y z'}},
        {'timestamp': iso(t0 + 15), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'r8', 'name': 'exec', 'arguments': 'store("over", ' + json.dumps('async (cmd, opts={}) => tools.exec_command({workdir: "sub2", cmd, ...opts})') + '); await eval(load("over"))("head -n 2 subfile.py", {workdir: "subdir"})'}},
        {'timestamp': iso(t0 + 16), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'r8', 'output': 'child_1 a b'}},
        # Multi-file sed -n '1,2p;2q' stops before second file, and continuous stream '1,2p' touches only first file.
        {'timestamp': iso(t0 + 17), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'r9', 'name': 'exec_command', 'arguments': json.dumps({'cmd': f'sed -n {q}1,2p;2q{q} sed_f1.py sed_f2.py'})}},
        {'timestamp': iso(t0 + 18), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'r9', 'output': 'f1_1 a b c d'}},
        {'timestamp': iso(t0 + 19), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'r10', 'name': 'exec_command', 'arguments': json.dumps({'cmd': f'sed -n {q}1,2p{q} sed_f1.py sed_f2.py'})}},
        {'timestamp': iso(t0 + 20), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'r10', 'output': 'f1_1 a b c d'}},
    ]
    p17_log.write_text(''.join(json.dumps(r) + chr(10) for r in p17_rows))
    meter.logs(d, p17_log, 'Codex', {}, t0 - 10, emit_usage=False)
    p17sid = meter.key(('Codex', '18181818-1818-1818-1818-181818181818'))
    p17got = d.execute('select op, full, sent, paged from pairs join attribution on pair=pairs.rowid where sid=? order by pairs.rowid', (p17sid,)).fetchall()
    # r2/r4=0; r6 wrun->sub2 (120, 12, 0); r7 fixed->sub2 dedup (0, 8, 1); r8 over->subdir (60, 6, 0);
    # r9 sed_f1 only (50, 10, 0); r10 sed_f1 dedup only (0, 10, 1). Zero rows for sed_f2 (60)!
    assert p17got == [
        ('focus-read', 120, 12, 0),
        ('focus-read', 0, 8, 1),
        ('focus-read', 60, 6, 0),
        ('focus-read', 50, 10, 0),
        ('focus-read', 0, 10, 1),
    ], p17got

    # 13. PR #17 Round 2 Codex findings:
    # - Transitive store dependencies (a -> b -> c) refresh and invalidate across hops.
    # - Default runner options (opts={workdir: "sub2"}) apply when omitted/undefined and yield to {} / null.
    # - Variadic .map() callback control flow and pre-call cmd mutations are rejected; clean .map() passes.
    p17r2_log = root / 'rollout-19191919-1919-1919-1919-191919191919.jsonl'
    p17r2_rows = [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        # Transitive chain a -> b -> c: redefine a from subdir to sub2, then invoke c.
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 't1', 'name': 'exec', 'arguments': 'store("a", ' + json.dumps('async cmd => tools.exec_command({cmd, workdir: "subdir"})') + '); store("b", ' + json.dumps('async cmd => eval(load("a"))(cmd)') + '); store("c", ' + json.dumps('async cmd => eval(load("b"))(cmd)') + ')'}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 't1', 'output': 'ok'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 't2', 'name': 'exec', 'arguments': 'store("a", ' + json.dumps('async cmd => tools.exec_command({cmd, workdir: "sub2"})') + '); await eval(load("c"))("head -n 3 subfile.py")'}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 't2', 'output': 'sub2_1 x y z'}},
        # Conditional taint on a invalidates b and c transitively; unconditional restore revives c cleanly.
        {'timestamp': iso(t0 + 5), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 't3', 'name': 'exec', 'arguments': 'if (false) store("a", ' + json.dumps('async cmd => tools.exec_command({cmd})') + '); await eval(load("c"))("tail -n 2 subfile.py")'}},
        {'timestamp': iso(t0 + 6), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 't3', 'output': 'sub2_29 x y z'}},
        {'timestamp': iso(t0 + 7), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 't4', 'name': 'exec', 'arguments': 'store("a", ' + json.dumps('async cmd => tools.exec_command({cmd, workdir: "sub2"})') + '); await eval(load("c"))("tail -n 2 subfile.py")'}},
        {'timestamp': iso(t0 + 8), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 't4', 'output': 'sub2_29 x y z'}},
        # Default runner options: omitted -> sub2; explicit {} -> root; dynamic default -> rejected.
        {'timestamp': iso(t0 + 9), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 't5', 'name': 'exec', 'arguments': 'store("defopt", ' + json.dumps('async (cmd, opts={workdir: "sub2"}) => tools.exec_command({cmd, ...opts})') + '); await eval(load("defopt"))("head -n 2 subfile.py")'}},
        {'timestamp': iso(t0 + 10), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 't5', 'output': 'sub2_1 x y z'}},
        {'timestamp': iso(t0 + 11), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 't6', 'name': 'exec', 'arguments': 'await eval(load("defopt"))("head -n 2 sub_root_only.py", {})'}},
        {'timestamp': iso(t0 + 12), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 't6', 'output': 'r_1 a b c d e'}},
        {'timestamp': iso(t0 + 13), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 't7', 'name': 'exec', 'arguments': 'store("dynopt", ' + json.dumps('async (cmd, opts=getOpts()) => tools.exec_command({cmd, ...opts})') + '); await eval(load("dynopt"))("head -n 2 sub_root_only.py")'}},
        {'timestamp': iso(t0 + 14), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 't7', 'output': 'r_1 a b c d e'}},
        # Variadic .map() with conditional callback return -> 0 rows; direct cmd mutation -> 0 rows; clean .map() -> 2 rows.
        {'timestamp': iso(t0 + 15), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 't8', 'name': 'exec', 'arguments': 'store("vcond", ' + json.dumps('async (...cmds) => Promise.all(cmds.map(cmd => { if (cmd.startsWith("head")) return; return tools.exec_command({cmd, workdir: "sub2"}); }))') + '); await eval(load("vcond"))("head -n 3 subfile.py")'}},
        {'timestamp': iso(t0 + 16), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 't8', 'output': 'sub2_1 x y z'}},
        {'timestamp': iso(t0 + 17), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 't9', 'name': 'exec', 'arguments': 'store("mutcmd", ' + json.dumps('async cmd => { cmd = "cat subfile.py"; return tools.exec_command({cmd, workdir: "sub2"}); }') + '); await eval(load("mutcmd"))("head -n 1 subfile.py")'}},
        {'timestamp': iso(t0 + 18), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 't9', 'output': 'sub2_1 x y z'}},
        {'timestamp': iso(t0 + 19), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 't10', 'name': 'exec', 'arguments': 'store("vclean", ' + json.dumps('async (...cmds) => Promise.all(cmds.map(cmd => tools.exec_command({cmd, workdir: "sub2"})))') + '); await eval(load("vclean"))("head -n 1 subfile.py", "tail -n 1 subfile.py")'}},
        {'timestamp': iso(t0 + 20), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 't10', 'output': 'sub2_1 x y z'}},
    ]
    p17r2_log.write_text(''.join(json.dumps(r) + chr(10) for r in p17r2_rows))
    meter.logs(d, p17r2_log, 'Codex', {}, t0 - 10, emit_usage=False)
    p17r2sid = meter.key(('Codex', '19191919-1919-1919-1919-191919191919'))
    p17r2got = d.execute('select op, full, sent, paged from pairs join attribution on pair=pairs.rowid where sid=? order by pairs.rowid', (p17r2sid,)).fetchall()
    # t2: sub2/subfile (120, 12, 0); t3: invalidated (0 rows); t4: restored tail sub2/subfile (0, 8, 1);
    # t5: defopt omitted opts -> sub2/subfile (0, 8, 1); t6: defopt explicit {} -> root/sub_root_only (300, 12, 0);
    # t7/t8/t9: rejected (0 rows); t10: vclean 2 calls on sub2/subfile (0, 4, 1) x2.
    assert p17r2got == [
        ('focus-read', 120, 12, 0),
        ('focus-read', 0, 8, 1),
        ('focus-read', 0, 8, 1),
        ('focus-read', 300, 12, 0),
        ('focus-read', 0, 4, 1),
        ('focus-read', 0, 4, 1),
    ], p17r2got

    # 14. PR #17 Round 3 Codex findings:
    # - Whitespace/comments before store (, load (, and eval ( work across direct calls and store_offs checkpoints.
    # - export expands all RHS values against pre-statement variables without $VAR prefix corruption.
    p17r3_log = root / 'rollout-20202020-2020-2020-2020-202020202020.jsonl'
    p17r3_rows = [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'w1', 'name': 'exec', 'arguments': 'store("wdir", "subdir"); store ("wdir", "sub2")'}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'w1', 'output': 'ok'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'w2', 'name': 'exec', 'arguments': 'await tools.exec_command ({cmd: "head -n 3 subfile.py", workdir: load ("wdir")})'}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'w2', 'output': 'sub2_1 x y z'}},
        {'timestamp': iso(t0 + 5), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'w3', 'name': 'exec', 'arguments': 'store /* gap */ ("wdir", "subdir"); store ("wrun", ' + json.dumps('async cmd => tools.exec_command({cmd, workdir: "sub2"})') + '); await eval (load /* gap */ ("wrun"))("tail -n 1 subfile.py")'}},
        {'timestamp': iso(t0 + 6), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'w3', 'output': 'sub2_30 x y z'}},
        {'timestamp': iso(t0 + 7), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'ex1', 'name': 'exec_command', 'arguments': json.dumps({'cmd': f'DIR={subdir}; DIR_SUB={sub2}; export DIR={sub2} FILE=$DIR/subfile.py; head -n 2 "$FILE"'})}},
        {'timestamp': iso(t0 + 8), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'ex1', 'output': 'child_1 a b'}},
        {'timestamp': iso(t0 + 9), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'ex2', 'name': 'exec_command', 'arguments': json.dumps({'cmd': f'DIR={subdir}; DIR_SUB={sub2}; head -n 1 "$DIR_SUB/subfile.py"'})}},
        {'timestamp': iso(t0 + 10), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'ex2', 'output': 'sub2_1 x y z'}},
    ]
    p17r3_log.write_text(''.join(json.dumps(r) + chr(10) for r in p17r3_rows))
    p17r3_state = {}
    meter.logs(d, p17r3_log, 'Codex', p17r3_state, t0 - 10, emit_usage=False)
    # Pad >350 KiB so store /* gap */ ("wdir", "subdir") falls before the 256 KiB trailing window.
    with p17r3_log.open('a') as fh:
        fh.write(chr(10).join(json.dumps({'timestamp': iso(t0 + 11), 'type': 'note', 'payload': 'x' * 500}) for _ in range(750)) + chr(10))
    meter.logs(d, p17r3_log, 'Codex', p17r3_state, t0 - 10, emit_usage=False)
    with p17r3_log.open('a') as fh:
        fh.write(json.dumps({'timestamp': iso(t0 + 12), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'w4', 'name': 'exec', 'arguments': 'await tools.exec_command({cmd: "tail -n 2 subfile.py", workdir: load("wdir")})'}}) + chr(10))
        fh.write(json.dumps({'timestamp': iso(t0 + 13), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'w4', 'output': 'child_19 a b'}}) + chr(10))
    meter.logs(d, p17r3_log, 'Codex', p17r3_state, t0 - 10, emit_usage=False)
    p17r3sid = meter.key(('Codex', '20202020-2020-2020-2020-202020202020'))
    p17r3got = d.execute('select op, full, sent, paged from pairs join attribution on pair=pairs.rowid where sid=? order by pairs.rowid', (p17r3sid,)).fetchall()
    # w2: sub2/subfile (120, 12, 0); w3: eval (load ("wrun")) -> sub2/subfile (0, 4, 1);
    # ex1: subdir/subfile (60, 6, 0); ex2: $DIR_SUB -> sub2/subfile (0, 4, 1);
    # w4: incremental store_offs checkpoint recovered subdir/subfile (0, 6, 1).
    assert p17r3got == [
        ('focus-read', 120, 12, 0),
        ('focus-read', 0, 4, 1),
        ('focus-read', 60, 6, 0),
        ('focus-read', 0, 4, 1),
        ('focus-read', 0, 6, 1),
    ], p17r3got

    # 15. PR #17 Round 4 Codex findings:
    # - export in one unwrapped shell call does not leak into sibling unwrapped calls in the same JS turn.
    # - Oversized (>128 KiB) truncated store checkpoint invalidates earlier recovered state rather than keeping stale values.
    p17r4_log = root / 'rollout-21212121-2121-2121-2121-212121212121.jsonl'
    p17r4_rows = [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'iso0', 'name': 'exec_command', 'arguments': json.dumps({'cmd': f'DIR={subdir}'})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'iso0', 'output': 'ok'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'iso1', 'name': 'exec', 'arguments': 'store("exrun", ' + json.dumps('async cmd => tools.exec_command({cmd: "export DIR=sub2; " + cmd})') + '); await eval(load("exrun"))("head -n 1 subfile.py"); await tools.exec_command({cmd: ' + json.dumps('head -n 2 "$DIR/subfile.py"') + '})'}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'iso1', 'output': 'child_1 a b'}},
    ]
    p17r4_log.write_text(''.join(json.dumps(r) + chr(10) for r in p17r4_rows))
    meter.logs(d, p17r4_log, 'Codex', {}, t0 - 10, emit_usage=False)
    p17r4sid = meter.key(('Codex', '21212121-2121-2121-2121-212121212121'))
    p17r4got = d.execute('select op, full, sent, paged from pairs join attribution on pair=pairs.rowid where sid=? order by pairs.rowid', (p17r4sid,)).fetchall()
    # In iso1, call 1 runs `export DIR=sub2; head -n 1 subfile.py` in root (250, 5, 0),
    # and call 2 reads `$DIR/subfile.py` with DIR still set to subdir (60, 6, 0).
    assert p17r4got == [('focus-read', 250, 5, 0), ('focus-read', 60, 6, 0)], p17r4got

    # Verify sibling variable isolation when call 1 itself reads `$DIR/subfile.py` after `export DIR=sub2`.
    p17r4b_log = root / 'rollout-22222222-2222-2222-2222-222222222222.jsonl'
    p17r4b_rows = [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'isb0', 'name': 'exec_command', 'arguments': json.dumps({'cmd': f'DIR={subdir}'})}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'isb0', 'output': 'ok'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'isb1', 'name': 'exec', 'arguments': 'store("exrun2", ' + json.dumps('async cmd => tools.exec_command({cmd: "export DIR=sub2; " + cmd})') + '); await eval(load("exrun2"))(' + json.dumps('head -n 1 "$DIR/subfile.py"') + '); await tools.exec_command({cmd: ' + json.dumps('head -n 2 "$DIR/subfile.py"') + '})'}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'isb1', 'output': 'child_1 a b'}},
    ]
    p17r4b_log.write_text(''.join(json.dumps(r) + chr(10) for r in p17r4b_rows))
    meter.logs(d, p17r4b_log, 'Codex', {}, t0 - 10, emit_usage=False)
    p17r4bsid = meter.key(('Codex', '22222222-2222-2222-2222-222222222222'))
    p17r4bgot = d.execute('select op, full, sent, paged from pairs join attribution on pair=pairs.rowid where sid=? order by pairs.rowid', (p17r4bsid,)).fetchall()
    # Call 1 exports DIR=sub2 -> sub2/subfile (120, 4, 0); call 2 keeps DIR=subdir -> subdir/subfile (60, 6, 0).
    assert p17r4bgot == [('focus-read', 120, 4, 0), ('focus-read', 60, 6, 0)], p17r4bgot

    trunc_log = root / 'rollout-23232323-2323-2323-2323-232323232323.jsonl'
    trunc_rows = [
        {'timestamp': iso(t0), 'type': 'session_meta', 'payload': {'cwd': str(root)}},
        {'timestamp': iso(t0 + 1), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'trc1', 'name': 'exec', 'arguments': 'store("bigdir", "subdir")'}},
        {'timestamp': iso(t0 + 2), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'trc1', 'output': 'ok'}},
        {'timestamp': iso(t0 + 3), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'trc2', 'name': 'exec', 'arguments': 'store("bigdir", "sub2") /* ' + ('z' * 140000) + ' */'}},
        {'timestamp': iso(t0 + 4), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'trc2', 'output': 'ok'}},
    ]
    trunc_log.write_text(''.join(json.dumps(r) + chr(10) for r in trunc_rows))
    trunc_state = {}
    meter.logs(d, trunc_log, 'Codex', trunc_state, t0 - 10, emit_usage=False)
    with trunc_log.open('a') as fh:
        fh.write(chr(10).join(json.dumps({'timestamp': iso(t0 + 5), 'type': 'note', 'payload': 'p' * 500}) for _ in range(600)) + chr(10))
    meter.logs(d, trunc_log, 'Codex', trunc_state, t0 - 10, emit_usage=False)
    with trunc_log.open('a') as fh:
        fh.write(json.dumps({'timestamp': iso(t0 + 6), 'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'trc3', 'name': 'exec', 'arguments': 'await tools.exec_command({cmd: "head -n 2 subfile.py", workdir: load("bigdir")})'}}) + chr(10))
        fh.write(json.dumps({'timestamp': iso(t0 + 7), 'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'trc3', 'output': 'sub2_1 x y z'}}) + chr(10))
    meter.logs(d, trunc_log, 'Codex', trunc_state, t0 - 10, emit_usage=False)
    trcsid = meter.key(('Codex', '23232323-2323-2323-2323-232323232323'))
    assert d.execute('select count(*) from pairs join attribution on pair=pairs.rowid where sid=?', (trcsid,)).fetchone()[0] == 0
    d.close()
"""], cwd=Path(__file__).resolve().parents[1]/'plugins/token-max/meter', check=True)
