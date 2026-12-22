#!/usr/bin/env python3
"""Link Token Max's PR Kit command and reference pages into your home directory."""

import argparse
import os
from pathlib import Path
import stat

PLUGIN = Path(__file__).resolve().parent


def links():
    local = Path.home() / ".local"
    data = Path(os.environ.get("XDG_DATA_HOME") or local / "share")
    yield PLUGIN / "prkit_cli.py", local / "bin/prkit"
    yield PLUGIN / "docs/prkit.1", local / "share/man/man1/prkit.1"
    yield PLUGIN / "docs/prkit.page.md", data / "tealdeer/pages/prkit.page.md"


def install(remove=False):
    pending = []
    for source, target in links():
        if target.is_symlink() and target.readlink() == source:
            if remove:
                target.unlink()
                print(f"Removed {target}")
        elif not remove:
            if target.exists() or target.is_symlink():
                raise FileExistsError(f"Refusing to replace {target}. Move it aside first.")
            pending.append((source, target))
        if not remove and not source.is_file():
            raise FileNotFoundError(source)
    if remove:
        return

    # Some ZIP extractors discard the executable bit.
    cli = PLUGIN / "prkit_cli.py"
    if not os.access(cli, os.X_OK):
        cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    created = []
    try:
        for source, target in pending:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(source)
            created.append((source, target))
    except OSError:
        for source, target in reversed(created):
            if target.is_symlink() and target.readlink() == source:
                target.unlink()
        raise
    print("PR Kit by swack-tools installed. Try ~/.local/bin/prkit --help, man prkit, or tldr prkit.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remove", action="store_true", help="unlink only this copy's command and pages")
    try:
        install(parser.parse_args().remove)
    except OSError as error:
        parser.error(str(error))
