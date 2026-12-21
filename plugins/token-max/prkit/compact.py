"""Bounded excerpts of private, content-addressed text snapshots."""

import hashlib
import os
import re
import tempfile
from pathlib import Path

from .store import home


def read(source, offset, limit, match, start, end, known):
    if not 1 <= limit <= 8000 or offset < 0 or start < 1 or (end and end < start):
        raise ValueError("invalid range or limit (1..8000)")
    root = home() / "pages"
    root.mkdir(mode=0o700, exist_ok=True)
    if source.startswith("@"):
        token = source[1:]
        if not re.fullmatch("[a-f0-9]{64}", token):
            raise ValueError("invalid handle")
        path = root / token
    else:
        file = Path(source)
        if not file.is_file():
            raise ValueError("expected a text file")
        h = hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
            try:
                with file.open(encoding="utf-8", errors="replace") as f:
                    for i, line in enumerate(f, 1):
                        if end and i > end:
                            break
                        if i < start or (match and match not in line):
                            continue
                        data = f"{i} {line}".encode()
                        tmp.write(data)
                        h.update(data)
                tmp.flush()
                token = h.hexdigest()
                path = root / token
                if not path.exists():
                    os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    if known == token:
        return {"unchanged": token}
    total = path.stat().st_size
    if offset > total:
        raise ValueError("offset beyond page")
    with path.open("rb") as f:
        f.seek(offset)
        text = f.read(limit * 4 + 4).decode("utf-8", errors="ignore")[:limit]
    nxt = offset + len(text.encode())
    return {
        "handle": "@" + token,
        "bytes": total,
        "offset": offset,
        "next": nxt if nxt < total else None,
        "text": text,
    }
