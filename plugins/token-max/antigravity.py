"""Link this unpacked distribution into Antigravity's global skills directory."""

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def inspect_links(destination):
    """Return link status tuples for each skill in this unpacked distribution."""
    entries = []
    for skill in sorted((ROOT / "skills").glob("*/SKILL.md")):
        source = skill.parent
        target = destination / source.name
        if target.is_symlink():
            current = target.readlink()
            state = "ok" if current == source else "mismatched"
        elif target.exists():
            current = None
            state = "conflict"
        else:
            current = None
            state = "missing"
        entries.append((source.name, source, target, state, current))
    return entries


def format_status(entries):
    """Format human-readable link status lines for each skill."""
    lines = []
    for name, _source, _target, state, current in entries:
        if state == "mismatched":
            lines.append(f"{name}: mismatched -> {current}")
        else:
            lines.append(f"{name}: {state}")
    return "\n".join(lines)


def status(destination):
    """Check whether every skill points to this distribution without writing."""
    entries = inspect_links(destination)
    ok = bool(entries) and all(state == "ok" for _, _, _, state, _ in entries)
    return ok, format_status(entries)


def install(destination, remove=False, repair=False):
    entries = inspect_links(destination)
    pending = []
    for _name, source, target, state, _current in entries:
        if state == "ok":
            if remove:
                target.unlink()
        elif remove:
            continue
        elif state == "conflict" or (state == "mismatched" and not repair):
            raise FileExistsError(f"Refusing to replace {target}")
        else:
            pending.append((source, target, state))
    if pending:
        destination.mkdir(parents=True, exist_ok=True)
    for source, target, state in pending:
        if state == "mismatched":
            target.unlink()
        target.symlink_to(source, target_is_directory=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--remove", action="store_true",
                      help="Remove skill links pointing to this distribution.")
    mode.add_argument("--status", action="store_true",
                      help="Report skill link status without changing files.")
    mode.add_argument("--repair", action="store_true",
                      help="Link missing skills and replace mismatched symlinks.")
    args = parser.parse_args()
    destination = Path.home() / ".gemini/config/skills"
    try:
        if args.status:
            ok, report = status(destination)
            if report:
                print(report)
            raise SystemExit(0 if ok else 1)
        install(destination, remove=args.remove, repair=args.repair)
    except OSError as error:
        parser.error(str(error))
