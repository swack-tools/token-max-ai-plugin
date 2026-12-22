"""Explicitly prepare or manage the optional, silent macOS meter."""
import argparse
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import subprocess
import sys
import venv

SRC = Path(__file__).resolve().parent
HOME = Path.home()
BASE = HOME / ".local/share/token-max-meter"
BIN = HOME / ".local/bin"
APP = HOME / "Applications/Token Max.app"
PY = BASE / ".venv/bin/python"
AGENTS = HOME / "Library/LaunchAgents"
LABELS = ("local.token-max.meter", "local.token-max.menubar")
TOOLS = {"tm-focus": "focus.py", "tm-prkit": "bridge.py", "token-meter": "meter.py"}


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def prepare():
    # Never build or store counters inside a plugin checkout or release archive.
    for path in [BASE, APP, *(BIN / name for name in TOOLS),
                 *(AGENTS / (name + ".plist") for name in LABELS)]:
        if os.path.lexists(path):
            raise SystemExit(f"Already exists, leaving installation unchanged: {path}")
    BASE.mkdir(mode=0o700, parents=True)
    for name in ("meter.py", "focus_meter.py", "wire.py", "bridge.py", "README.md",
                 "test_meter.py", "test_focus.py"):
        shutil.copyfile(SRC / name, BASE / name)
    shutil.copyfile(SRC.parent / "skills/token-focus/scripts/focus.py", BASE / "focus.py")
    for rel in ("plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
        manifest = SRC.parent / rel
        if manifest.is_file():
            shutil.copyfile(manifest, BASE / "plugin.json")
            break
    shutil.copytree(SRC.parent / "prkit", BASE / "prkit",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (BASE / "MenuBar").mkdir()
    for name in ("main.swift", "build.sh", "check.py"):
        shutil.copyfile(SRC / "MenuBar" / name, BASE / "MenuBar" / name)
    venv.create(BASE / ".venv", with_pip=True, symlinks=True)
    run(PY, "-m", "pip", "install", "--disable-pip-version-check", "tiktoken==0.14.0")
    run(PY, "-c", "import tiktoken; tiktoken.get_encoding('o200k_base')",
        env={**os.environ, "TIKTOKEN_CACHE_DIR": str(BASE / "cache")})
    run("/bin/zsh", BASE / "MenuBar/build.sh")
    run(PY, "-c", "import meter; meter.connect().close()", cwd=BASE)
    BIN.mkdir(parents=True, exist_ok=True)
    for name, script in TOOLS.items():
        tool = BIN / name
        with tool.open("x") as stream:
            command = shlex.join([str(PY), "-E", "-s", str(BASE / script)])
            stream.write('#!/bin/sh\nexec ' + command + ' "$@"\n')
        tool.chmod(0o700)
    print("Prepared. Run start to begin local tracking.")


def agents(start):
    if not (BASE / "focus.py").is_file() or not PY.is_file():
        raise SystemExit("Run prepare first.")
    domain = f"gui/{os.getuid()}"
    AGENTS.mkdir(parents=True, exist_ok=True)
    jobs = [
        dict(ProgramArguments=[str(PY), "-E", "-s", str(BASE / "meter.py"), "--tick"],
             StartInterval=60, Nice=15, LowPriorityIO=True, ProcessType="Background"),
        dict(ProgramArguments=[str(APP / "Contents/MacOS/TokenMax")],
             LimitLoadToSessionType="Aqua"),
    ]
    for label, job in zip(LABELS, jobs):
        file = AGENTS / (label + ".plist")
        data = plistlib.dumps(dict(Label=label, RunAtLoad=True, **job))
        if file.is_symlink() or (file.exists() and file.read_bytes() != data):
            raise SystemExit(f"Refusing to change unrelated agent: {file}")
        if start:
            if not file.exists():
                with file.open("xb") as f:
                    f.write(data)
            if not loaded(domain, label):
                run("launchctl", "bootstrap", domain, file)
        elif file.exists():
            if loaded(domain, label):
                run("launchctl", "bootout", domain, file)
            file.unlink()


def loaded(domain, label):
    return subprocess.run(["launchctl", "print", f"{domain}/{label}"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "start", "stop"])
    args = parser.parse_args()
    if sys.platform != "darwin" or sys.version_info < (3, 12):
        parser.error("Requires macOS and Python 3.12 or newer.")
    if args.action == "prepare":
        prepare()
    else:
        agents(args.action == "start")
