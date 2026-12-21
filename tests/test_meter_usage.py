import subprocess
import sys
import unittest
from pathlib import Path


class MeterUsageTests(unittest.TestCase):
    def test_codex_shared_counters(self):
        # Isolate the meter's private umask and database from the test runner.
        subprocess.run([sys.executable, "-c", """
import json, tempfile, meter
from pathlib import Path

def record(n, response):
    total = dict(input_tokens=n, cached_input_tokens=n//2, output_tokens=n//10)
    if response:
        kind = 'token_usage_record'
        payload = dict(thread_token_usage=total, usage=total, response_id=str(n))
    else:
        kind = 'event_msg'
        payload = dict(type='token_count', info=dict(total_token_usage=total))
    return json.dumps(dict(timestamp='2026-01-01T12:00:00Z', type=kind, payload=payload)) + chr(10)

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
            stream.write(record(300, True)*2 + record(300, False))
        meter.logs(d, path, 'Codex', state, 0)
        assert meter.totals(d, 0) == (300, 150, 30)
        assert d.execute('select count(*) from usage').fetchone()[0] == 2
        d.close()
"""], cwd=Path(__file__).resolve().parents[1]/'plugins/token-max/meter', check=True)
