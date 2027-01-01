"""Private snapshots and validation evidence for Token Focus."""
import difflib
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

LIMIT = 1024 * 1024
PREVIEW = 2400
FIELDS = ("goal", "helpers", "decisions", "completed", "evidence", "risks", "next", "gates")
IDENTITIES = ("CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID", "CODEX_THREAD_ID",
              "CODEX_SESSION_ID")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def scope(key):
    identity = next((os.environ[k] for k in IDENTITIES if os.getenv(k, "").strip()), "")
    return digest(json.dumps([identity, str(Path.cwd()), key]).encode())


def add_commands(sub):
    import focus_recovery
    report = sub.add_parser("report", help="Run a trusted report and compare successful output")
    report.add_argument("--auto", action="store_true", help="Choose the shorter complete representation")
    report.add_argument("key")
    report.add_argument("command", nargs="+")
    for op in ("delta", "checkpoint", "resume", "verify"):
        cmd = sub.add_parser(op)
        cmd.add_argument("key")
        if op in ("checkpoint", "resume"):
            focus_recovery.options(cmd)
        if op == "resume":
            cmd.add_argument("--lean", action="store_true",
                             help="Compact resume with references to identical handoff fields")
            cmd.add_argument("--compact", action="store_true",
                             help="Keep handoff fields and source exceptions without repeating matched scope")
            cmd.add_argument("--pending", action="store_true",
                             help="Group unchanged sources with no pending spans")
            cmd.add_argument("--brief", action="store_true",
                             help="Keep all handoff fields and pending spans. Omit old spans and hashes.")
        if op == "checkpoint":
            cmd.add_argument("--file", type=Path, action="append", default=[],
                             help="Pin a nonsensitive text file as historical evidence")
        if op == "delta":
            cmd.add_argument("path", type=Path)
        if op == "verify":
            cmd.add_argument("--check", action="append", required=True,
                             help="Explicit JSON argument array for one independent check")


def snapshot(folder, content):
    target = folder / digest(content)
    if not target.exists():
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
            tmp.write(content)
        os.replace(tmp.name, target)
    if digest(target.read_bytes()) != target.name:
        raise ValueError("Snapshot integrity check failed.")
    return target


def changes(old, new, context=2):
    if old is None:
        return "first", new[:PREVIEW], len(new) > PREVIEW
    if old == new:
        return "unchanged", "", False
    a, b = old.splitlines(True), new.splitlines(True)
    if len(a) + len(b) > 20000:
        return "changed", "Large diff. Compare the two evidence files.", True
    parts = difflib.unified_diff(a, b, "previous", "current", n=context)
    text = ""
    for piece in parts:
        text += piece if piece.endswith("\n") else piece + "\n\\ No newline\n"
        if len(text) > PREVIEW:
            return "changed", text[:PREVIEW], True
    return "changed", text, False


def checks(values):
    if len(values) > 32:
        raise ValueError("Split batches larger than 32 checks.")
    commands = [json.loads(x) for x in values]
    for cmd in commands:
        if not isinstance(cmd, list) or not cmd or not all(
                isinstance(x, str) and "\0" not in x for x in cmd) or not cmd[0]:
            raise ValueError("Each check needs a nonempty JSON argument array.")
    return commands


def verify(folder, commands, previous):
    run = Path(tempfile.mkdtemp(prefix="run-", dir=folder))
    rows = []
    for index, command in enumerate(commands, 1):
        start = time.monotonic()
        path = run / f"{index}.log"
        with path.open("xb") as out:
            try:
                code = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=out,
                                      stderr=subprocess.STDOUT, check=False).returncode
            except OSError as exc:
                out.write(f"Could not launch check (errno {exc.errno})\n".encode())
                code = 125
        hasher = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(65536), b""):
                hasher.update(block)
        rows.append(dict(index=index, command=digest(json.dumps(command).encode()),
                         output=hasher.hexdigest(), code=code, bytes=path.stat().st_size,
                         seconds=round(time.monotonic()-start, 3)))
    manifest = run / "manifest.json"
    manifest.write_text(json.dumps(rows, indent=2))
    prior = json.loads(previous.read_text()) if previous else []
    changed = [row["index"] for i, row in enumerate(rows)
               if i >= len(prior) or any(row[k] != prior[i][k] for k in ("code", "command", "output"))]
    failed = {row["index"]:row["code"] for row in rows if row["code"]}
    result = dict(checks=len(rows), failed=failed, changed=changed, removed=max(0,len(prior)-len(rows)))
    code = next(iter(failed.values()), 0)
    return manifest, result, 128-code if code < 0 else code


def report(folder, command, pointer, auto=False):
    """Always run the command. Only complete successful text becomes a baseline."""
    previous = folder / pointer.read_text() if pointer.exists() else None
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as out:
        path = Path(out.name)
        try:
            code = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=subprocess.STDOUT, check=False).returncode
        except OSError as exc:
            out.write(f"Launch failed (errno {exc.errno})".encode())
            code = 125
    result = dict(report=1, code=code, evidence=str(path), truncated=True,
                  status="failed" if code else "inspect", bytes=path.stat().st_size)
    if not code and result["bytes"] <= LIMIT:
        data = path.read_bytes()
        try:
            text = data.decode()
        except UnicodeDecodeError:
            text = None
        if text is not None and b"\0" not in data:
            old = None
            if previous:
                raw = previous.read_bytes()
                if digest(raw) == previous.name:
                    old = raw.decode()
            status, preview, truncated = changes(old, text)
            saved = snapshot(folder, data)
            result.update(status=status, evidence=str(saved), truncated=truncated)
            if status == "changed":
                result["previous"] = str(previous)
            if preview:
                result["text"] = preview
            tmp = pointer.with_suffix(".tmp")
            tmp.write_text(saved.name)
            os.replace(tmp, pointer)
            path.unlink()
            if auto and not truncated:
                short = dict(report=1, code=0, status=status, truncated=False)
                if status != "unchanged":
                    short["text"] = text
                    short["full"] = True
                def size(obj):
                    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode())
                # Only a complete diff can stand in for the full report. Keep
                # both evidence paths on truncation and all raw failure output.
                choices = [result, short]
                if status == "changed" and preview:
                    # Hunk coordinates preserve location without repeating unchanged lines.
                    # Never substitute a partial patch for a complete one.
                    _, tight, cut = changes(old, text, context=0)
                    for patch in (preview, tight if not cut else ""):
                        if patch:
                            choices.append(dict(report=1, code=0, status=status, truncated=False,
                                                text=patch, full=False))
                result = min(choices, key=size)
    if result["status"] in ("failed", "inspect"):
        pointer.unlink(missing_ok=True)
        result["action"] = "Inspect the raw evidence in full."
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 128-code if code < 0 else code


def run(args, root, installed):
    import fcntl
    import focus_recovery
    folder = root / "work" / scope(args.key)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    pointer = folder / ("checkpoint" if args.op == "resume" else args.op)
    if args.op in ("checkpoint", "resume"):
        client = focus_recovery.profile(args)["client"]
        if client or args.reviewer != "work":
            key = json.dumps([client, args.reviewer]).encode()
            pointer = folder / ("checkpoint-" + digest(key))
    if args.op == "report":
        if not any(os.getenv(k, "").strip() for k in IDENTITIES):
            raise ValueError("A session identity is required for reports.")
        pointer = folder / ("report-" + digest(json.dumps(args.command).encode()))
    legacy = (args.op == "resume" and args.reviewer == "work" and not pointer.exists()
              and (folder / "checkpoint").is_file())
    if legacy:
        pointer = folder / "checkpoint"
    with (folder / (pointer.name + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Key busy. Reuse the current observer.") from None
        if args.op == "report":
            return report(folder, args.command, pointer, args.auto)
        previous = folder / pointer.read_text() if pointer.exists() else None
        if args.op == "resume":
            if not previous:
                raise ValueError("No checkpoint for this key, session and directory.")
            raw = previous.read_bytes()
            if digest(raw) != previous.name:
                raise ValueError("Checkpoint integrity check failed.")
            note = json.loads(raw)
            if legacy:
                if not isinstance(note, dict) or set(note) != set(FIELDS):
                    raise ValueError("Only untracked notes can use the legacy checkpoint path.")
                print("Legacy checkpoint has no client label. Verify ownership and save a new checkpoint.",
                      file=sys.stderr)
            if args.lean:
                args.compact = True
                # References always point directly to literal text in this response.
                # Never remove a field based on a previous turn or saved receipt.
                seen = {}
                for field in FIELDS:
                    value = note[field]
                    if value in seen and len(value) >= 40:
                        note[field] = {"same_as": seen[value]}
                    else:
                        seen[value] = field
            if args.compact:
                args.pending = True
            if "sources" in note:
                note["sources"] = focus_recovery.resume(args, root, note["sources"])
            else:
                if client:
                    with focus_recovery.ledger(root, args) as book:
                        focus_recovery.clear_context(book)
                if args.revision or args.base:
                    note["sources"] = dict(same_scope=False, files=[], action="Untracked checkpoint. Revalidate.")
            if client:
                interrupted = focus_recovery.reset_reads(root)
                if interrupted:
                    note["interrupted_reads"] = interrupted
                    note["read_action"] = "Recheck pending selections from your checkpoint. Use --full."
            if args.compact:
                sources = note.get("sources", {})
                # Only elide metadata proven equal to the caller's scope.
                # Preserve every exception, pending span, and usable cursor.
                if sources.get("same_scope"):
                    sources.pop("saved_scope")
                    if sources.get("continuation") is None:
                        sources.pop("continuation")
                    if not sources["files"]:
                        sources.pop("files")
            print(json.dumps(note, ensure_ascii=False, separators=(",", ":") if args.compact else None))
            return 0
        code = 0
        if args.op == "verify":
            path, result, code = verify(folder, checks(args.check), previous)
        elif args.op == "checkpoint":
            raw = sys.stdin.buffer.read(8193)
            if len(raw) > 8192:
                raise ValueError("Checkpoint exceeds 8192 bytes.")
            note = json.loads(raw)
            if not isinstance(note, dict) or set(note) != set(FIELDS) or not all(
                    isinstance(v, str) and v.strip() for v in note.values()):
                raise ValueError("Supply nonempty text fields: " + ", ".join(FIELDS))
            if args.file or args.revision or args.base or args.reviewer != "work":
                note["sources"] = focus_recovery.capture(args, root)
            path = snapshot(folder, json.dumps(note, ensure_ascii=False, indent=2).encode())
            result = dict(saved=True)
            manifest = dict(checkpoint=path.name, directory=str(Path.cwd()),
                            revision=args.revision, base=args.base, reviewer=args.reviewer,
                            ownership="unchanged", transfer="Confirm owner and revalidate live state before continuing.",
                            handoff={k: note[k] for k in FIELDS})
            result["manifest"] = str(snapshot(folder, json.dumps(manifest, ensure_ascii=False).encode()))
        else:
            if not args.path.is_file():
                raise ValueError("Choose a regular UTF-8 file.")
            with args.path.open("rb") as stream:
                data = stream.read(LIMIT+1)
            if len(data) > LIMIT or b"\0" in data:
                raise ValueError("Use compact-read for large files. Exclude binary data.")
            full = data.decode()
            path = snapshot(folder, data)
            status, text, truncated = changes(previous.read_bytes().decode() if previous else None, full)
            result = dict(status=status, text=text, truncated=truncated)
        result.update(evidence=str(path), previous=str(previous) if previous else None)
        tmp = pointer.with_suffix(".tmp")
        tmp.write_text(str(path.relative_to(folder)))
        os.replace(tmp, pointer)
        payload = json.dumps(result, ensure_ascii=False)
        print(payload, flush=True)
        if installed and (args.op == "checkpoint" or (args.op == "delta" and full)):
            try:
                import focus_meter
                if args.op == "checkpoint":
                    focus_meter.checkpoint_hint()  # A completed checkpoint needs no reminder.
                else:
                    focus_meter.record("read", full, payload)
            except Exception:
                pass  # Telemetry must never change the command result.
        return code


def git_report(args, root, emit):
    """Compare a fresh tracked working tree patch only to an acknowledged snapshot."""
    import re
    import focus_recovery
    focus_recovery.require_session()
    if not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", args.base):
        raise ValueError("Supply the full base commit ID.")
    if subprocess.check_output(["git", "cat-file", "-t", args.base]).strip() != b"commit":
        raise ValueError("Expected a commit.")
    command = ["git", "--no-pager", "diff", "--no-color", "--no-ext-diff",
               "--no-textconv", "--binary", args.base, "--", *args.paths]
    with tempfile.TemporaryFile() as output:
        subprocess.run(command, stdout=output, check=True)
        output.seek(0)
        data = output.read(LIMIT+1)
    if len(data) > LIMIT or b"GIT binary patch" in data or b"\0" in data:
        raise ValueError("Choose a smaller text-only selection.")
    current = data.decode()
    key = digest(json.dumps([focus_recovery.label(args.context), args.base, args.paths,
                             focus_recovery.label(args.reviewer)]).encode())
    folder = root / "patches" / scope(key)
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    with focus_recovery.assist_book(root) as book:
        patches = book.setdefault("patches", {})
        prior = patches.get(args.ack, {})
        previous = None
        if args.reviewer == "work" and prior.get("key") == key:
            saved = folder / prior["digest"]
            if saved.is_file():
                raw = saved.read_bytes()
                if digest(raw) == prior["digest"]:
                    previous = raw.decode()
        evidence = snapshot(folder, data)
        status, text, truncated = changes(previous, current)
        result = dict(status=status, text=text, truncated=truncated, evidence=str(evidence))
        if previous is not None:
            result["previous"] = str(saved)
        if args.reviewer == "work":
            import secrets
            token = secrets.token_hex(16)
            patches[token] = dict(key=key, digest=evidence.name)
            focus_recovery._trim(patches, 32)
            result["receipt"] = token
        emit(result)
