"""Link this unpacked distribution into Antigravity's global skills directory."""

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def install(destination, remove=False):
    pairs = [(p.parent, destination / p.parent.name)
             for p in sorted((ROOT / "skills").glob("*/SKILL.md"))]
    pending = []
    for source, target in pairs:
        if target.is_symlink() and target.readlink() == source:
            if remove:
                target.unlink()
        elif not remove:
            if target.exists() or target.is_symlink():
                raise FileExistsError(f"Refusing to replace {target}")
            pending.append((source, target))
    if pending:
        destination.mkdir(parents=True, exist_ok=True)
    for source, target in pending:
        target.symlink_to(source, target_is_directory=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remove", action="store_true")
    try:
        install(Path.home() / ".gemini/config/skills", parser.parse_args().remove)
    except OSError as error:
        parser.error(str(error))
