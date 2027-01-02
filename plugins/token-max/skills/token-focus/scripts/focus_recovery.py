"""Local read planning. Reuse only explicitly acknowledged, unchanged excerpts."""
import difflib
import fcntl
import json
import os
import secrets
from pathlib import Path
import tempfile
from contextlib import contextmanager

from focus_work import IDENTITIES, LIMIT, PREVIEW, digest, scope, snapshot

PAGE = 5000
MAX_FILES = 12
MAX_RANGES = 64
MAX_SPANS = 128


def options(parser):
    parser.add_argument("--revision", help="Immutable source revision")
    parser.add_argument("--base", help="Base revision for a comparison or review")
    parser.add_argument("--reviewer", default="work", help="Separate each reviewer's evidence")


def commands(sub):
    p = sub.add_parser("ranges", help="Read a union of literal line ranges and record displayed spans")
    p.add_argument("key")
    p.add_argument("--range", nargs=3, action="append",
                   metavar=("FILE", "START", "END"))
    p.add_argument("--cursor", help="Continue a previous page of this exact selection")
    options(p)
    p.add_argument("--context", help="Unique turn and context label for scoped overlap")
    p.add_argument("--page-bytes", type=int,
                   help="Limit numbered row bytes per page, excluding metadata")
    p.add_argument("--reuse", help="Receipt from a fully inspected page in the same context")
    p = sub.add_parser("compare", help="Compare each file to the same explicit baseline")
    p.add_argument("baseline", type=Path)
    p.add_argument("variants", type=Path, nargs="+")


def require_session():
    if not any(os.getenv(k, "").strip() for k in IDENTITIES):
        raise ValueError("Tracked reads need a session ID. Use read for untracked access.")


def label(value):
    if value is not None and (not value.strip() or len(value.encode()) > 256):
        raise ValueError("Use a nonempty label of at most 256 bytes.")
    return value


def profile(args):
    label(args.key)
    return dict(revision=label(args.revision), base=label(args.base), reviewer=label(args.reviewer),
                client=next((k.split("_")[0] for k in IDENTITIES if os.getenv(k, "").strip()), None))


def _path(path):
    # Keep the requested name to detect changed symlink targets on resume.
    return str(Path(path).absolute())


def _read(path):
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"Expected a regular file: {path}")
    with path.open("rb") as stream:
        data = stream.read(LIMIT+1)
    if len(data) > LIMIT or b"\0" in data:
        raise ValueError(f"Use compact-read for large or binary inputs: {path}")
    return data.decode("utf-8")


def _merge(spans):
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + 1:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    return merged


def _bounded(spans, anchors):
    """Prefer the current selection's prefixes and page over old high lines."""
    if len(spans) <= MAX_SPANS:
        return spans
    # At most 64 requested starts and 64 page starts, even across a cursor.
    def active(span):
        return any(span[0] <= line <= span[1] for line in anchors)
    return sorted(sorted(spans, key=active)[-MAX_SPANS:])


def _pending(requested, displayed):
    """Unseen parts of this plan, including pages after the current file."""
    missing = []
    for start, end in requested:
        for lo, hi in displayed:
            if lo > end:
                break
            if lo > start:
                missing.append([start, lo - 1])
            start = max(start, hi + 1)
            if start > end:
                break
        if start <= end:
            missing.append([start, end])
    return missing


@contextmanager
def ledger(root, args):
    require_session()
    folder = root / "work" / scope(args.key)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = digest(json.dumps([profile(args)["client"], label(args.reviewer)]).encode())
    path = folder / ("reads-" + key)
    with (folder / ("lock-" + key)).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Read ledger busy. Retry after the current read.") from None
        data = json.loads(path.read_text()) if path.exists() else {}
        yield data
        with tempfile.NamedTemporaryFile(dir=folder, delete=False, mode="w") as tmp:
            json.dump(data, tmp)
        os.replace(tmp.name, path)


def _selection(args):
    if len(args.range) > MAX_RANGES:
        raise ValueError("Split requests above 64 ranges.")
    files = {}
    for file, start, end in args.range:
        file = _path(file)
        start, end = int(start), int(end)
        if start < 1 or end < start:
            raise ValueError("Use inclusive, positive ranges.")
        files.setdefault(file, []).append([start, end])
    if len(files) > MAX_FILES:
        raise ValueError("Split requests above 12 files.")
    lines, plan = {}, {}
    for name, spans in files.items():
        text = _read(name)
        lines[name] = text.splitlines(keepends=True)
        merged = _merge(spans)
        if merged[-1][1] > len(lines[name]):
            raise ValueError(f"Range exceeds {len(lines[name])} lines in {name}.")
        plan[name] = dict(sha256=digest(text.encode()), spans=merged)
    return plan, lines


def clear_context(book):
    book.pop("context", None)
    book.pop("receipts", None)
    for item in book.get("files", {}).values():
        item.pop("in_context", None)
        item.pop("last_overlap", None)


@contextmanager
def ranges(args, root):
    """Commit progress only when the caller successfully flushes this page."""
    require_session()
    identity = profile(args)
    if not identity["revision"]:
        raise ValueError("Name the revision. Use read for untracked access.")
    context = label(args.context)
    if args.page_bytes is not None and not 1 <= args.page_bytes <= PAGE:
        raise ValueError("Choose a row budget of 1 to 5000 bytes.")
    if args.reuse and not context:
        raise ValueError("Reuse needs a unique turn and context.")
    result = dict(files=[], next=None, shadow_only=not args.reuse)
    with ledger(root, args) as book:
        if book.get("scope") != identity:
            book.clear()
            book.update(scope=identity, context=context, files={})
        elif book.get("context") != context:
            clear_context(book)
            book["context"] = context
        if not args.range:
            saved = book.get("continuation", {})
            if not args.cursor or saved.get("cursor") != args.cursor:
                raise ValueError("Supply --range or the most recent next cursor for this scope.")
            args.range = saved["ranges"]
        plan, lines = _selection(args)
        seed_parts = [scope(args.key), identity, context, plan]
        receipts = book.setdefault("receipts", {})
        acknowledged = {}
        if args.reuse:
            if args.reuse not in receipts:
                raise ValueError("Unknown or expired receipt. Read again without --reuse.")
            seed_parts.append(args.reuse)
            for name, item in receipts[args.reuse].items():
                if name not in plan:
                    continue
                if plan[name]["sha256"] != item["sha256"]:
                    raise ValueError("File changed. Restart without --reuse or --cursor.")
                acknowledged[name] = item["spans"]
            if not acknowledged:
                raise ValueError("No matching files. Restart without --reuse.")
            result["reused"] = []
        seed = json.dumps(seed_parts).encode()
        start = 0
        if args.cursor is not None:
            start = int(args.cursor.partition("-")[0])
            if start < 1 or args.cursor != _cursor(seed, start):
                raise ValueError("Selection, file or scope changed. Restart without the cursor.")
        recorded = book["files"]
        offset = size = 0
        for name, entry in plan.items():
            checksum = entry["sha256"]
            prior = recorded.pop(name, {})
            if prior.get("sha256") != checksum:
                prior = {}
            displayed = prior.get("displayed", [])
            visible = prior.get("in_context", [])
            rows, shown, overlap = [], [], []
            spans = _pending(entry["spans"], acknowledged.get(name, []))
            if args.reuse:
                reused = _pending(entry["spans"], spans)
                if reused:
                    result["reused"].append(dict(path=name, spans=reused))
            for lo, hi in spans:
                if offset + hi - lo + 1 <= start:
                    offset += hi - lo + 1
                    continue
                for n in range(lo, hi+1):
                    if offset < start:
                        offset += 1
                        continue
                    line = lines[name][n-1]
                    encoded = json.dumps([n, line], ensure_ascii=False)
                    cost = len(encoded.encode() if args.page_bytes else encoded) + 1
                    if size + cost > (args.page_bytes or PAGE):
                        if not size:
                            raise ValueError("Long line. Increase the row budget or use compact-read.")
                        result["next"] = _cursor(seed, offset)
                        break
                    size += cost
                    offset += 1
                    rows.append([n, line])
                    shown.append([n, n])
                    if context and any(a <= n <= b for a, b in visible):
                        overlap.append([n, n])
                if result["next"]:
                    break
            recorded[name] = dict(sha256=checksum, displayed=_merge(displayed+shown),
                                  in_context=_merge(visible+shown) if context else [],
                                  pending=prior.get("pending", []),
                                  last_overlap=_merge(overlap)[-MAX_SPANS:])
            if rows:
                result["files"].append(dict(path=name, sha256=checksum, rows=rows,
                                            overlap=_merge(overlap), displayed=_merge(shown)))
            if result["next"]:
                break
        if not size and (start or not args.reuse):
            raise ValueError("Cursor outside selection.")
        pages = {item["path"]: item["displayed"] for item in result["files"]}
        for name, entry in plan.items():
            old = recorded.get(name, {})
            if old.get("sha256") != entry["sha256"]:
                old = recorded[name] = dict(sha256=entry["sha256"], displayed=[])
            requested = _merge(old.get("pending", []) + entry["spans"])
            old["pending"] = _pending(requested, old["displayed"])
            anchors = [lo for lo, _ in entry["spans"] + pages.get(name, [])]
            for key in ("displayed", "in_context"):
                if key in old:
                    old[key] = _bounded(old[key], anchors)
            if len(old["pending"]) > MAX_SPANS:
                raise ValueError("Too many pending ranges. Finish earlier pages or use a new key.")
        while len(recorded) > MAX_RANGES:
            evict = next((name for name, item in recorded.items()
                          if name not in plan and not item.get("pending")), None)
            if evict is None:
                raise ValueError("Too many pending files. Finish earlier pages or use a new key.")
            del recorded[evict]
        # Save only paths and spans. Re-read and hash every file on continuation.
        if result["next"]:
            book["continuation"] = dict(cursor=result["next"], ranges=args.range,
                                        reusable=bool(args.reuse), context=context,
                                        hashes={k: v["sha256"] for k, v in plan.items()})
        else:
            book.pop("continuation", None)
        if context:
            # Only the receipt at the end of a delivered page can acknowledge it.
            # Never extend a receipt with unrelated or unacknowledged ledger rows.
            evidence = {}
            for name, entry in plan.items():
                spans = _merge(acknowledged.get(name, []) + pages.get(name, []))
                if spans:
                    evidence[name] = dict(sha256=entry["sha256"], spans=spans[-MAX_SPANS:])
            token = secrets.token_hex(16)
            receipts[token] = evidence
            if len(receipts) > 16:
                del receipts[next(key for key in receipts if key != args.reuse)]
            result["receipt"] = token
        yield result


def _cursor(seed, n):
    return str(n) + "-" + digest(seed + str(n).encode())


def capture(args, root):
    files = list(dict.fromkeys(_path(p) for p in args.file))
    if len(files) > MAX_FILES:
        raise ValueError("Choose at most 12 evidence files.")
    identity = profile(args)
    if not identity["revision"]:
        raise ValueError("Provide the revision with a tracked checkpoint.")
    saved = []
    with ledger(root, args) as book:
        tracked = book.get("files", {}) if book.get("scope") == identity else {}
        for file in files:
            sha = digest(_read(file).encode())
            old = tracked.get(file, {})
            if old.get("sha256") != sha:
                old = {}
            saved.append(dict(path=file, sha256=sha, displayed=old.get("displayed", []),
                              pending=old.get("pending", [])))
        page = book.get("continuation")
        if (tracked and page and not page["reusable"]
                and page["hashes"].items() <= {f["path"]: f["sha256"] for f in saved}.items()):
            return dict(scope=identity, files=saved, continuation=page)
    return dict(scope=identity, files=saved)


def resume(args, root, data):
    current = profile(args)
    same = current == data["scope"] and bool(current["revision"])
    results = []
    with ledger(root, args) as book:
        # A resume never certifies that old text remains in the current context.
        clear_context(book)
        for item in data["files"]:
            try:
                sha = digest(_read(item["path"]).encode())
                state = "same_bytes" if sha == item["sha256"] else "changed"
            except (OSError, ValueError):
                state = "unavailable"
            valid = same and state == "same_bytes"
            results.append(dict(path=item["path"], sha256=item["sha256"], state=state,
                                previously_displayed=item["displayed"] if valid else [],
                                pending=item.get("pending", []) if valid else []))
        page = data.get("continuation")
        available = (same and page and book.get("scope") == current
                     and page == book.get("continuation")
                     and all(f["state"] == "same_bytes" for f in results))
    grouped = {}
    if getattr(args, "pending", False) and same:
        keep = [item for item in results if item["state"] != "same_bytes" or item["pending"]]
        grouped["unchanged_without_pending"] = len(results) - len(keep)
        results = keep
    if args.brief or getattr(args, "pending", False):
        for item in results:
            item.pop("previously_displayed")
            item.pop("sha256")
    return dict(**grouped, saved_scope=data["scope"], same_scope=same, files=results,
                continuation=(dict(cursor=page["cursor"], context=page["context"])
                              if available else None),
                action="Historical only. Refresh live state, checks, ownership and review.")


def compare(args, root):
    if len(args.variants) > MAX_FILES:
        raise ValueError("Compare up to 12 variants at a time.")
    paths = [args.baseline, *args.variants]
    if len({p.resolve() for p in paths}) != len(paths):
        raise ValueError("Choose distinct baseline and variant paths.")
    raw = [_read(p) for p in paths]
    folder = root / "work" / "comparisons"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    evidence = [snapshot(folder, text.encode()) for text in raw]
    a = raw[0].splitlines(keepends=True)
    result = dict(baseline=str(paths[0]), evidence=str(evidence[0]), variants=[])
    budget = PREVIEW
    for path, value, saved in zip(paths[1:], raw[1:], evidence[1:]):
        item = dict(path=str(path), evidence=str(saved), same_bytes=value == raw[0])
        if not item["same_bytes"]:
            b = value.splitlines(keepends=True)
            # Bound worst-case matching work. A complete replacement is still lossless.
            if len(a)*len(b) > 4000000:
                edits = [(0, len(a), b)]
            else:
                matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
                edits = [(i, j, b[k:l]) for tag, i, j, k, l in matcher.get_opcodes()
                         if tag != "equal"]
            # Exact newlines and trailing spaces survive JSON round trips.
            body = "".join(json.dumps(dict(start=i, stop=j, removed=a[i:j], lines=lines), ensure_ascii=False)
                           + "\n" for i, j, lines in edits)
            diff = snapshot(folder, body.encode())
            preview = body[:budget]
            budget -= len(preview)
            item.update(edits=len(edits), diff=str(diff), preview=preview,
                        truncated=len(body) > len(preview))
        result["variants"].append(item)
    return result


def assist_options(parser):
    options(parser)
    parser.add_argument("--also", nargs=2, type=int, metavar=("START", "END"), action="append",
                        default=[], help="Merge another same-file range before paging")
    parser.add_argument("--context", help="Unique turn/reset label for acknowledged reads")
    parser.add_argument("--cursor", help="Repeat the selection with this page cursor")
    parser.add_argument("--page-bytes", type=int, default=PAGE, help="Escaped text budget")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--inspected", action="store_true",
                      help="Automatically reuse all prior complete single pages inspected in this serial context")
    mode.add_argument("--ack", help="Comma-separated receipts of inspected pages in this context")
    mode.add_argument("--full", action="store_true", help="Show every requested row across pages")


def assist_book(root):
    from types import SimpleNamespace
    return ledger(root / "assist", SimpleNamespace(key="read", reviewer="work",
                                                  revision=None, base=None))


def check_page(raw, book):
    """Match the exact emitted page. Inspection remains a separate decision."""
    try:
        page = json.loads(raw)
        token = page["receipt"]
        if book["tokens"][token].get("page") == digest(raw.rstrip(b"\r\n")):
            return token
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Invalid page or expired receipt. Restart with --full.") from exc
    raise ValueError("Incomplete, changed or unknown page. Restart with --full and a new context.")


def reset_reads(root):
    with assist_book(root) as book:
        pending = len(book.pop("pending", {}))
        book.pop("patches", None)
        book.pop("tokens", None)
        book.pop("seen", None)
        book.pop("complete", None)
        return pending


def _window(args, lines):
    lo = args.start
    hi = args.end if args.end is not None else lo + 79
    if args.match is not None:
        hit = next((i for i in range(lo, len(lines)+1) if args.match in lines[i-1]), None)
        if hit is None:
            raise ValueError("No literal match at or after start.")
        lo, hi = max(lo, hit-args.radius), hit+args.radius
    hi = min(hi, len(lines))
    if lo > hi:
        raise ValueError("Empty range.")
    return lo, hi


def _trim(mapping, limit):
    while len(mapping) > limit:
        del mapping[next(iter(mapping))]


@contextmanager
def assisted(args, root):
    from contextlib import nullcontext
    from collections import Counter

    if not 1 <= args.page_bytes <= PAGE:
        raise ValueError("Choose a text budget of 1 to 5000 bytes.")
    tracked = any(os.getenv(k, "").strip() for k in IDENTITIES)
    text = _read(args.path)
    lines = text.splitlines(keepends=True)
    lo, hi = _window(args, lines)
    # Merge only within this snapshot. A gap is never a delivered line.
    if len(args.also) > 15:
        raise ValueError("Choose at most 16 ranges per read.")
    spans = [[lo, hi]]
    for start, end in args.also:
        if not 1 <= start <= end or start > len(lines):
            raise ValueError("Invalid additional range.")
        spans.append([start, min(end, len(lines))])
    # Clip the preflight union only after validating every start against EOF.
    if hasattr(args, "planned_ranges"):
        selection = [[a, min(b, len(lines))] for a, b in args.planned_ranges]
    else:
        selection = _merge(spans)
    lo, hi = selection[0][0], selection[-1][1]
    # Bind the receipt to the complete file, even for a one-line selection.
    key = digest(json.dumps([_path(args.path), digest(text.encode()), label(args.context),
                             label(args.reviewer), label(args.base), label(args.revision)]).encode())
    seed = [key, lo, hi, args.ack, args.full]
    if args.also:
        seed.append(spans)
    compact = getattr(args, "compact", False) and args.reviewer == "work" and not args.full
    if compact:
        seed.append("compact")
    quick = getattr(args, "quick", False)
    if quick:
        seed.append("slice")
    def cursor(n):
        return str(n) + "-" + digest(json.dumps([seed, n]).encode())[:24]

    with assist_book(root) if tracked else nullcontext({}) as book:
        tokens = book.setdefault("tokens", {})
        seen = book.setdefault("seen", {})
        pending = book.setdefault("pending", {})
        counters = Counter(book.get("counts", {}))
        # Treat the list as one acknowledgment. Never skip a subset on a stale receipt.
        receipts = args.ack.split(",") if args.ack else []
        if len(receipts) > 16:
            raise ValueError("Combine at most 16 inspected receipts.")
        prior = [tokens.get(token, {}) for token in receipts]
        allowed = tracked and args.context and args.reviewer == "work" and not args.full
        # A serial reader attests to every complete single page in this context.
        # Never infer inspection from overlap statistics or incomplete page chains.
        complete = book.setdefault("complete", {})
        automatic = complete.get(key, []) if allowed and args.inspected else []
        if args.inspected:
            if not args.context:
                raise ValueError("Use --inspected only with a unique context.")
            # Freeze the coverage for paging. Intervening reads may invalidate
            # a cursor, but must never silently enlarge its skipped ranges.
            seed.extend(["inspected", automatic])
        if args.cursor:
            n = int(args.cursor.split("-")[0])
            if not lo <= n <= hi or args.cursor != cursor(n):
                raise ValueError("Selection or file changed. Restart at the first page.")
            lo = n
        valid = allowed and bool(prior) and all(item.get("key") == key for item in prior)
        if args.ack and not valid and args.cursor:
            raise ValueError("Expired acknowledgment. Restart the selection without --ack.")
        known = _merge([span for item in prior for span in item["spans"]]) if valid else automatic
        body, skipped, shown = [], [], []
        size = 0
        through, following = lo - 1, None
        for n in (i for a, b in selection for i in range(max(lo, a), b + 1)):
            if any(a <= n <= b for a, b in known):
                through = n
                skipped.append([n, n])
                continue
            row = str(n) + " " + lines[n-1].rstrip("\r\n") + "\n"
            cost = len(json.dumps(row, ensure_ascii=False).encode()) - 2
            if size + cost > args.page_bytes:
                if not shown and not skipped:
                    raise ValueError("Increase --page-bytes or use compact-read for long lines.")
                following = n
                break
            through = n
            body.append(row)
            shown.append([n, n])
            size += cost
        result = dict(assisted_read=1, start=lo, through=through, lines=len(lines), text="".join(body),
                      next=cursor(following) if following else None)
        if args.also:
            result["ranges"] = [[max(a, lo), min(b, through)] for a, b in selection
                                if b >= lo and a <= through]
            duplicates = sum(min(b, through) - max(a, lo) + 1 for a, b in spans
                             if b >= lo and a <= through) - len(shown) - len(skipped)
            result["deduplicated"] = duplicates
            counters["deduplicated"] += duplicates
        # Keep numbered evidence for gaps, reviews, and short pages. Preserve endings.
        if compact and shown and len(shown) == through - lo + 1:
            raw = "".join(lines[lo-1:through])
            if len(json.dumps(raw, ensure_ascii=False).encode()) - 2 + 16 < size:
                result.update(compact=True, text=raw)
                counters["compact_pages"] += 1
        if args.ack and not valid:
            seed[3] = None
            result["next"] = cursor(following) if following else None
            result["fallback"] = "No matching acknowledgment. Omit --ack on continuation."
            counters["fallbacks"] += 1
        if skipped:
            result["reused"] = _merge(skipped)
        overlap = sum(any(a <= n <= b for a, b in seen.get(key, [])) for n, _ in shown)
        if overlap:
            result["overlap_lines"] = overlap
        if tracked:
            if args.full:
                complete.pop(key, None)
            elif allowed and not args.cursor and not result["next"] and not args.ack:
                complete[key] = _merge(complete.get(key, []) + shown)[-MAX_SPANS:]
                _trim(complete, 64)
            if args.inspected:
                counters.update(auto_pages=1, auto_reused=len(skipped))
                if skipped:
                    result["automatic"] = True
            seen[key] = _merge(seen.get(key, []) + shown)[-MAX_SPANS:]
            _trim(seen, 64)
            plan = digest(json.dumps(seed).encode())
            if result["next"]:
                pending[plan] = [following, hi]
                _trim(pending, 64)
            else:
                pending.pop(plan, None)
            counters.update(pages=1, displayed=len(shown), repeated=overlap,
                            reused=len(skipped), acknowledged_pages=int(bool(valid)))
            book["counts"] = dict(counters)
            if allowed:
                token = "r" + secrets.token_urlsafe(16)
                tokens[token] = dict(key=key, spans=_merge(known + shown)[-MAX_SPANS:])
                _trim(tokens, 64)
                result["receipt"] = token
                if overlap and not result["next"] and not args.ack:
                    result["hint"] = ("Bundle ranges with --also. After inspection in this context: --ack="
                                      + token)
            elif overlap and not quick and not args.context and not args.full and args.reviewer == "work":
                result["hint"] = "For future overlaps use --context TURN-RESET from the first read."
        if quick:
            result["slice"] = True
            if getattr(args, "numeric_route", False):
                result["numeric"] = True
        # Bind the receipt to the complete wire page, including the checksum.
        body = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        result["stamp"] = digest(body.encode())[:16]
        if "receipt" in result:
            tokens[result["receipt"]]["page"] = digest(
                json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode())
        yield text, result
