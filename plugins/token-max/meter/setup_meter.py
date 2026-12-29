"""Explicitly prepare, update, or manage the optional, silent macOS meter."""
import argparse
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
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
METER_FILES = (
    ("meter.py", 0o700),
    ("focus_meter.py", 0o600),
    ("wire.py", 0o600),
    ("bridge.py", 0o700),
    ("README.md", 0o600),
    ("test_meter.py", 0o600),
    ("test_focus.py", 0o600),
)
MENUBAR_FILES = (
    ("main.swift", 0o600),
    ("build.sh", 0o700),
    ("check.py", 0o600),
)


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def _wrapper_script(script):
    command = shlex.join([str(PY), "-E", "-s", str(BASE / script)])
    return '#!/bin/sh\nexec ' + command + ' "$@"\n'


def _manifest_source():
    for rel in ("plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
        manifest = SRC.parent / rel
        if manifest.is_file():
            return manifest
    return None


def _copy_atomic(src_path, dst_path, mode):
    fd, tmp_name = tempfile.mkstemp(dir=dst_path.parent, prefix=f".{dst_path.name}.")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copyfile(src_path, tmp_path)
        tmp_path.chmod(mode)
        os.replace(tmp_path, dst_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _copy_prkit_atomic():
    src_dir = SRC.parent / "prkit"
    dst_dir = BASE / "prkit"
    new_dir = Path(tempfile.mkdtemp(prefix=".prkit-new-", dir=BASE))
    backup_dir = None
    try:
        shutil.copytree(
            src_dir,
            new_dir,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            dirs_exist_ok=True,
        )
        new_dir.chmod(0o700)
        if os.path.lexists(dst_dir):
            backup_dir = Path(tempfile.mkdtemp(prefix=".prkit-old-", dir=BASE))
            backup_dir.rmdir()
            dst_dir.rename(backup_dir)
        new_dir.rename(dst_dir)
        if backup_dir is not None:
            shutil.rmtree(backup_dir)
    except Exception:
        if backup_dir is not None and os.path.lexists(backup_dir) and not os.path.lexists(dst_dir):
            backup_dir.rename(dst_dir)
        shutil.rmtree(new_dir, ignore_errors=True)
        raise


def _ensure_tiktoken():
    env = {**os.environ, "TIKTOKEN_CACHE_DIR": str(BASE / "cache")}
    probe = subprocess.run(
        [str(PY), "-c", "import tiktoken; assert tiktoken.__version__ == '0.14.0'; tiktoken.get_encoding('o200k_base')"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if probe.returncode == 0:
        return
    run(PY, "-m", "pip", "install", "--disable-pip-version-check", "tiktoken==0.14.0")
    run(PY, "-c", "import tiktoken; tiktoken.get_encoding('o200k_base')", env=env)


def _agent_jobs():
    jobs = [
        dict(ProgramArguments=[str(PY), "-E", "-s", str(BASE / "meter.py"), "--tick"],
             StartInterval=60, Nice=15, LowPriorityIO=True, ProcessType="Background"),
        dict(ProgramArguments=[str(APP / "Contents/MacOS/TokenMax")],
             LimitLoadToSessionType="Aqua"),
    ]
    return [(label, plistlib.dumps(dict(Label=label, RunAtLoad=True, **job)))
            for label, job in zip(LABELS, jobs)]


def _validate_update_targets():
    if BASE.is_symlink() or not BASE.is_dir() or not (BASE / "meter.py").is_file() or not PY.is_file():
        raise SystemExit("Existing meter installation not found. Run prepare first.")
    for app_dir in (APP, APP / "Contents", APP / "Contents/MacOS", APP / "Contents/_CodeSignature"):
        if app_dir.is_symlink() or (os.path.lexists(app_dir) and not app_dir.is_dir()):
            raise SystemExit(f"Refusing to change unexpected app path: {app_dir}")
    if APP.is_dir():
        for item in APP.rglob("*"):
            if item.is_symlink():
                raise SystemExit(f"Refusing to change symlinked app item: {item}")
    for subdir in (BASE / "MenuBar", BASE / "prkit"):
        if subdir.is_symlink() or (os.path.lexists(subdir) and not subdir.is_dir()):
            raise SystemExit(f"Refusing to change unexpected directory: {subdir}")
    managed_files = (
        [BASE / name for name, _ in METER_FILES]
        + [BASE / "focus.py", BASE / "focus_work.py", BASE / "focus_monitor.py", BASE / "focus_signals.py",
           BASE / "focus_recovery.py", BASE / "plugin.json"]
        + [BASE / "MenuBar" / name for name, _ in MENUBAR_FILES]
        + [BASE / "MenuBar/TokenMax", APP / "Contents/MacOS/TokenMax", APP / "Contents/Info.plist"]
    )
    for target in managed_files:
        if target.is_symlink() or (os.path.lexists(target) and not target.is_file()):
            raise SystemExit(f"Refusing to replace unexpected file: {target}")
    for name, script in TOOLS.items():
        tool = BIN / name
        if os.path.lexists(tool):
            if tool.is_symlink() or not tool.is_file() or tool.read_text() != _wrapper_script(script):
                raise SystemExit(f"Refusing to change unrelated command: {tool}")
    for label, data in _agent_jobs():
        file = AGENTS / (label + ".plist")
        if file.is_symlink() or (os.path.lexists(file) and (not file.is_file() or file.read_bytes() != data)):
            raise SystemExit(f"Refusing to change unrelated agent: {file}")


def prepare():
    # Never build or store counters inside a plugin checkout or release archive.
    for path in [BASE, APP, *(BIN / name for name in TOOLS),
                 *(AGENTS / (name + ".plist") for name in LABELS)]:
        if os.path.lexists(path):
            raise SystemExit(f"Already exists, leaving installation unchanged: {path}")
    BASE.mkdir(mode=0o700, parents=True)
    for name, mode in METER_FILES:
        _copy_atomic(SRC / name, BASE / name, mode)
    for name in ("focus_signals.py", "focus_recovery.py", "focus_work.py", "focus_monitor.py", "focus.py"):
        _copy_atomic(SRC.parent / "skills/token-focus/scripts" / name, BASE / name, 0o700)
    manifest = _manifest_source()
    if manifest is not None:
        _copy_atomic(manifest, BASE / "plugin.json", 0o600)
    shutil.copytree(SRC.parent / "prkit", BASE / "prkit",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (BASE / "MenuBar").mkdir(mode=0o700)
    for name, mode in MENUBAR_FILES:
        _copy_atomic(SRC / "MenuBar" / name, BASE / "MenuBar" / name, mode)
    venv.create(BASE / ".venv", with_pip=True, symlinks=True)
    _ensure_tiktoken()
    run("/bin/zsh", BASE / "MenuBar/build.sh")
    run(PY, "-c", "import meter; meter.connect().close()", cwd=BASE)
    BIN.mkdir(parents=True, exist_ok=True)
    for name, script in TOOLS.items():
        tool = BIN / name
        with tool.open("x") as stream:
            stream.write(_wrapper_script(script))
        tool.chmod(0o700)
    print("Prepared. Run start to begin local tracking.")


def update():
    """Refresh code, docs, and the menu bar app while preserving local history."""
    _validate_update_targets()
    for name, mode in METER_FILES:
        _copy_atomic(SRC / name, BASE / name, mode)
    for name in ("focus_signals.py", "focus_recovery.py", "focus_work.py", "focus_monitor.py", "focus.py"):
        _copy_atomic(SRC.parent / "skills/token-focus/scripts" / name, BASE / name, 0o700)
    manifest = _manifest_source()
    if manifest is not None:
        _copy_atomic(manifest, BASE / "plugin.json", 0o600)
    (BASE / "MenuBar").mkdir(mode=0o700, exist_ok=True)
    for name, mode in MENUBAR_FILES:
        _copy_atomic(SRC / "MenuBar" / name, BASE / "MenuBar" / name, mode)
    _copy_prkit_atomic()
    _ensure_tiktoken()
    run("/bin/zsh", BASE / "MenuBar/build.sh")
    run(PY, "-c", "import meter; meter.connect().close()", cwd=BASE)
    BIN.mkdir(parents=True, exist_ok=True)
    for name, script in TOOLS.items():
        tool = BIN / name
        if not os.path.lexists(tool):
            with tool.open("x") as stream:
                stream.write(_wrapper_script(script))
            tool.chmod(0o700)
    domain = f"gui/{os.getuid()}"
    menubar = LABELS[1]
    if loaded(domain, menubar):
        run("launchctl", "kickstart", "-k", f"{domain}/{menubar}")
    print("Updated local meter installation.")


def agents(start):
    if not (BASE / "focus.py").is_file() or not PY.is_file():
        raise SystemExit("Run prepare first.")
    domain = f"gui/{os.getuid()}"
    AGENTS.mkdir(parents=True, exist_ok=True)
    for label, data in _agent_jobs():
        file = AGENTS / (label + ".plist")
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
    parser.add_argument("action", choices=["prepare", "update", "start", "stop"])
    args = parser.parse_args()
    if sys.platform != "darwin" or sys.version_info < (3, 12):
        parser.error("Requires macOS and Python 3.12 or newer.")
    if args.action == "prepare":
        prepare()
    elif args.action == "update":
        update()
    else:
        agents(args.action == "start")
