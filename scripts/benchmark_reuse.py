"""Compare complete command exchanges on matched local reads, including command overhead."""
import argparse
import difflib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

import tiktoken

HERE = Path(__file__).resolve().parents[1]
CLI = Path("plugins/token-max/skills/token-focus/scripts/focus.py")


def replay(root, folder, name, content, selection, reuse, encoder):
    path = folder / name
    path.write_bytes(content)
    lines = content.decode().splitlines(keepends=True)
    env = dict(HOME=str(folder), CODEX_THREAD_ID="benchmark", PATH=os.environ["PATH"])
    seen = {}
    total = calls = 0
    receipt = None
    for start, end in selection:
        args = ["ranges", name, "--revision", "sample", "--context", "turn-1",
                "--range", name, str(start), str(end)]
        if reuse and receipt:
            args += ["--reuse", receipt]
        current = args
        collected = {}
        while True:
            output = subprocess.check_output([sys.executable, root / CLI, *current],
                                             cwd=folder, env=env).decode()
            total += len(encoder.encode_ordinary(shlex.join(["tm-focus", *current])))
            total += len(encoder.encode_ordinary(output))
            calls += 1
            page = json.loads(output)
            for file in page["files"]:
                for n, text in file["rows"]:
                    if n in collected or text != lines[n - 1]:
                        raise ValueError("Duplicate or changed row")
                    collected[n] = text
            for item in page.get("reused", []):
                for lo, hi in item["spans"]:
                    for n in range(lo, hi + 1):
                        collected[n] = seen[n]
            if not page["next"]:
                break
            current = args + ["--cursor", page["next"]]
        if collected != {n: lines[n - 1] for n in range(start, end + 1)}:
            raise ValueError("Incomplete selection")
        seen.update(collected)
        if reuse:
            receipt = page["receipt"]
    return dict(tokens=total, calls=calls)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=HERE, help="Trusted checkout to run")
    baseline = parser.parse_args().baseline.resolve()
    encoder = tiktoken.get_encoding("o200k_base")
    source = (HERE / CLI.with_name("focus_recovery.py")).read_bytes()
    lines = source.decode().splitlines(keepends=True)
    patch = "".join(difflib.unified_diff(lines, lines[60:], "a/source", "b/source")).encode()
    workloads = [
        ("source", source, [(1, 60), (20, 75), (20, 75)]),
        ("saved.diff", patch, [(1, 60), (1, 60)]),
        ("control", source, [(1, 40), (41, 80)]),
        ("paged", source, [(1, 200)]),
    ]
    results = {}
    with tempfile.TemporaryDirectory() as temp:
        for name, content, spans in workloads:
            pair = []
            for mode, root in enumerate((baseline, HERE)):
                folder = Path(temp) / str(mode)
                folder.mkdir(exist_ok=True)
                pair.append(replay(root, folder, name, content, spans, mode, encoder))
            before, after = pair
            results[name] = dict(baseline=before, candidate=after,
                                 saved=before["tokens"] - after["tokens"])
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
