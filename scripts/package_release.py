#!/usr/bin/env python3
"""Build clean Claude and Codex plugin ZIP archives for a tagged release."""
import hashlib
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/token-max"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist/release"
EXCLUDED_PARTS = {".git", "__pycache__", "node_modules"}
EXCLUDED_NAMES = {".DS_Store", "Thumbs.db"}


def archive(path: Path, client: str) -> None:
    files = []
    for source in PLUGIN.rglob("*"):
        if not source.is_file() or source.is_symlink():
            continue
        rel = source.relative_to(PLUGIN)
        if any(part in EXCLUDED_PARTS for part in rel.parts) or source.name in EXCLUDED_NAMES:
            continue
        if client == "claude" and (rel.parts[0] == ".codex-plugin" or rel.as_posix() == "plugin.json"):
            continue
        if client == "codex" and rel.parts[0] == ".claude-plugin":
            continue
        files.append((source, rel.as_posix()))
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for source, rel in sorted(files, key=lambda item: item[1]):
            info = zipfile.ZipInfo(f"token-max/{rel}", date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            zf.writestr(info, source.read_bytes())


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    assets = []
    for client in ("claude", "codex"):
        target = OUT / f"token-max-{client}.zip"
        archive(target, client)
        assets.append(target)
    sums = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in assets)
    (OUT / "SHA256SUMS").write_text(sums)
    print(f"Created {len(assets)} release ZIPs and SHA256SUMS in {OUT}")


if __name__ == "__main__":
    main()
