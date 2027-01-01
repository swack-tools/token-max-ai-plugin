"""Offline payload comparison. No live thread changes or provider savings estimates."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

CLI = Path(__file__).resolve().parents[1] / "skills/token-focus/scripts/focus.py"


def benchmark():
    with tempfile.TemporaryDirectory() as tmp:
        def call(thread, op, *args, note=None):
            env = dict(HOME=tmp, PATH=os.environ["PATH"], CODEX_THREAD_ID=thread)
            result = subprocess.run([sys.executable, CLI, op, "trial", *args],
                                    input=json.dumps(note), text=True, capture_output=True,
                                    cwd=tmp, env=env, check=True)
            return json.loads(result.stdout)

        note = dict(goal="Validate docs", helpers="One observer", completed="Unit tests passed",
                    decisions="Keep 120K", evidence="Local test log", risks="CI pending",
                    next="Check CI and independent review", gates="All tests and review required")
        saved = call("source", "checkpoint", note=note)
        manifest = json.loads(Path(saved["manifest"]).read_text())
        if manifest["handoff"] != note or manifest["ownership"] != "unchanged":
            raise ValueError("Invalid handoff")
        # Simulate verified transfer of fixture fields only. No real session is touched.
        call("destination", "checkpoint", note=manifest["handoff"])
        sizes = {}
        for thread, flags in [("source", []), ("destination", ["--lean"])]:
            result = call(thread, "resume", *flags)
            if any(result[k] != v for k, v in note.items()):
                raise ValueError("Lost checkpoint data")
            sizes[thread] = len(json.dumps(result, separators=(",", ":")).encode())
        return sizes


if __name__ == "__main__":
    print("Fixture resume bytes only", benchmark())
