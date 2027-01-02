#!/usr/bin/env python3
"""Bounded local context tools. Optional offline meter, no network calls."""
import argparse
import collections
import json
from pathlib import Path
import shutil
import subprocess
import sqlite3
import sys

ROOT = Path.home() / ".local/share/token-max-meter"
LIMIT = 1024 * 1024
PAGE = 5000


def search(path, pattern, offset):
    rg = shutil.which("rg") or "/opt/homebrew/bin/rg"
    args = [rg, "--no-config", "--color=never", "--no-heading", "-H", "-n",
            "--null", "-F", "--", pattern, path]
    with subprocess.Popen(args, stdout=subprocess.PIPE) as proc:
        raw = proc.stdout.read(LIMIT + 1)
        if len(raw) > LIMIT:
            proc.kill()
            raise ValueError("Over 1 MiB of matches. Narrow the path or literal.")
        code = proc.wait()
        if code not in (0, 1):
            raise ValueError("Search incomplete. Check ripgrep diagnostics.")
    counts = collections.Counter()
    full = []
    for line in raw.decode().split("\n"):
        if not line:
            continue
        name, rest = line.split("\0", 1)
        counts[name] += 1
        full.append(name + ":" + rest + "\n")
    rows = counts.most_common()
    page = []
    for name, n in rows[offset:offset+30]:
        if page and sum(len(x[0]) for x in page) + len(name) > PAGE:
            break
        page.append((name, n))
    end = offset + len(page)
    return "".join(full), dict(matches=len(full), files=len(rows), counts=page,
                                next=end if end < len(rows) else None)


def excerpt(path, start, end, match, radius):
    if not path.is_file():
        raise ValueError("Choose a regular file.")
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT or b"\0" in raw:
        raise ValueError("Use compact-read or a range tool for larger or binary inputs.")
    full = raw.decode()
    lines = full.splitlines()
    if match is not None:
        hit = next((i for i, line in enumerate(lines, 1) if i >= start and match in line), None)
        if not hit:
            raise ValueError("No literal match at or after start.")
        # Reserve space for the hit before adding any leading context.
        lower = max(start, hit - radius)
        start, end = hit, hit + radius
        budget = PAGE - len(str(hit)) - len(lines[hit-1]) - 2
        while start > lower:
            cost = len(str(start-1)) + len(lines[start-2]) + 2
            if cost > budget:
                break
            budget -= cost
            start -= 1
    end = min(end or start + 79, len(lines))
    if start > end:
        raise ValueError("Empty range.")
    text = ""
    for i in range(start, end+1):
        row = str(i) + " " + lines[i-1] + "\n"
        if len(text) + len(row) > PAGE:
            if not text:
                raise ValueError("Long line. Use compact-read.")
            break
        text += row
    return full, dict(start=start, through=start+text.count("\n")-1, lines=len(lines), text=text)


def advisory():
    try:
        import focus_meter
        hint = focus_meter.checkpoint_hint()
        if hint:
            print(hint, file=sys.stderr)
    except (ImportError, OSError, sqlite3.Error):
        pass  # Optional local meter.


def emit_page(result):
    """Check the actual writes before allowing a tracked page to commit."""
    data = json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n"
    # TextIOWrapper can silently drop a write to a full pipe in Python's -u mode.
    stream = getattr(sys.stdout, "buffer", None)
    if stream is None:
        stream = sys.stdout
    else:
        data = data.encode("utf-8")
    while data:
        written = stream.write(data)
        if not written or written < 0 or written > len(data):
            raise OSError("Could not deliver the full page. Retry the same selection.")
        data = data[written:]
    stream.flush()


def main():
    parser = argparse.ArgumentParser()
    parser.epilog = "tm-focus sed -n '1,20p;15,40p' FILE prints a merged JSON slice."
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("status")
    s = sub.add_parser("search")
    s.add_argument("literal")
    s.add_argument("path", nargs="?", default=".")
    s.add_argument("--offset", type=int, default=0)
    for op in ("read", "handoff"):
        p = sub.add_parser(op)
        p.add_argument("path", type=Path)
        p.add_argument("--start", type=int, default=1)
        g = p.add_mutually_exclusive_group()
        g.add_argument("--end", type=int)
        g.add_argument("--match")
        p.add_argument("--radius", type=int, default=12)
    import focus_work
    focus_work.add_commands(sub)
    import focus_recovery
    focus_recovery.commands(sub)
    focus_recovery.assist_options(sub.choices["read"])
    quick = sub.add_parser("slice", help="Fresh work read: slice FILE 1:20 15:40")
    quick.add_argument("path", type=Path)
    quick.add_argument("spans", nargs="+", metavar="START:END")
    quick.add_argument("--cursor")
    budget = quick.add_mutually_exclusive_group()
    budget.add_argument("--page-bytes", type=int, default=1800)
    budget.add_argument("--batch-size", type=int, choices=range(1, 9),
                        help="Divide 1800 text bytes among simultaneous reads")
    quick.add_argument("--full", action="store_true")
    focus_recovery.options(quick)
    quick.set_defaults(match=None, radius=12, compact=True, context=None, ack=None,
                       inspected=False, plan=False, quick=True)
    sub.add_parser("check-page", help="Check a saved assisted JSON page on stdin before acknowledgment")
    lines = sub.add_parser("lines", help="Read FILE START END TURN-RESET")
    lines.add_argument("path", type=Path)
    lines.add_argument("start", type=int)
    lines.add_argument("end", type=int)
    lines.add_argument("label")
    lines.set_defaults(match=None, radius=12)
    lines.add_argument("--plan", action="store_true", help="Preview requested spans without opening the file")
    layout = lines.add_mutually_exclusive_group()
    layout.add_argument("--compact", action="store_true", default=True,
                        help="Drop redundant row numbers on continuous work pages (default)")
    layout.add_argument("--numbered", dest="compact", action="store_false",
                        help="Always show line numbers")
    focus_recovery.assist_options(lines)
    sub.add_parser("read-stats", help="Local counts for this session and directory")
    patch = sub.add_parser("git-diff", help="Refresh a nonsensitive tracked patch against a commit")
    patch.add_argument("--base", required=True)
    patch.add_argument("--context", required=True)
    patch.add_argument("--reviewer", default="work")
    patch.add_argument("--ack")
    patch.add_argument("paths", nargs="*")
    import focus_monitor
    focus_monitor.add_command(sub)
    plan = sub.add_parser("wait-plan", help="Budget sequential waits in concurrent lanes")
    plan.add_argument("--rounds", type=int, default=1)
    plan.add_argument("lanes", nargs="+", help="Comma-separated sequential waits in ms")
    cell = sub.add_parser("observe", help="Print a bounded Codex observer cell")
    cell.add_argument("ids", nargs="*", type=int)
    cell.add_argument("--launch", type=int, default=0, metavar="COUNT")
    cell.add_argument("--batch", action="store_true", help="Group silent independent successes")
    cell.add_argument("--watch", action="store_true", help="One PR watcher window")
    follow = sub.add_parser("continue-cell", help="Print same-cell wait arguments for a live observer")
    follow.add_argument("cell_id")
    follow.add_argument("--budget-ms", type=int, default=340000)
    follow.add_argument("--limit-ms", type=int, help="Remaining authorization or host cap")
    # Route literal print ranges through the same planner without invoking a shell.
    argv = sys.argv[1:]
    if argv[:1] == ["sed"]:
        import re
        if (len(argv) < 4 or argv[1] != "-n" or argv[3].startswith("-")
                or not re.fullmatch(r"[0-9]+,[0-9]+p(?:;[0-9]+,[0-9]+p){0,15}", argv[2])):
            parser.error("Use tm-focus sed -n '1,20p;15,40p' FILE [slice options].")
        argv = ["slice", argv[3], argv[2], *argv[4:]]
    a = parser.parse_args(argv)
    a.numeric_route = sys.argv[1:2] == ["sed"]
    if a.op == "slice":
        import re
        if a.batch_size:
            a.page_bytes = 1800 // a.batch_size
        # Accept only literal numeric print ranges. Never evaluate a program.
        if len(a.spans) == 1 and re.fullmatch(r"[0-9]+,[0-9]+p(?:;[0-9]+,[0-9]+p){0,15}", a.spans[0]):
            a.spans = [part[:-1].replace(",", ":") for part in a.spans[0].split(";")]
        if len(a.spans) > 16 or any(not re.fullmatch(r"[0-9]{1,9}:[0-9]{1,9}", x) for x in a.spans):
            parser.error("Choose up to 16 START:END spans.")
        (a.start, a.end), *a.also = [list(map(int, x.split(":"))) for x in a.spans]
    if a.op in ("lines", "slice"):
        if a.op == "lines" and (a.context is not None or not a.label.strip()):
            parser.error("Choose a positive range and one unique context label.")
        if a.reviewer != "work":
            if a.ack is not None:
                parser.error("Review requires fresh reads.")
            a.full = True
        # Plan on positions only. Never infer that a previous snapshot is still valid.
        spans = [[a.start, a.end], *a.also]
        if len(spans) > 16 or any(not 1 <= x <= y for x, y in spans):
            parser.error("Choose at most 16 valid ranges.")
        merged = a.planned_ranges = focus_recovery._merge(spans)
        if a.plan:
            if a.cursor or a.ack is not None or a.inspected:
                parser.error("Plan before paging or acknowledging.")
            total = sum(y-x+1 for x, y in spans)
            unique = sum(y-x+1 for x, y in merged)
            print(json.dumps(dict(requested_ranges=merged, potential_duplicates=total-unique)))
            return
        a.op, a.context = "read", getattr(a, "label", None)
    installed = Path(__file__).resolve().parent == ROOT.resolve()
    work_root = ROOT if installed else ROOT.with_name("token-max-focus")
    try:
        if a.op == "continue-cell":
            print(json.dumps(focus_monitor.continuation(a.cell_id, a.budget_ms, a.limit_ms)))
            return
        if a.op == "observe":
            print(focus_monitor.observer_cell(a.ids, a.launch, a.watch, a.batch))
            return
        if a.op == "wait-plan":
            print(json.dumps(focus_monitor.wait_plan(a.rounds, a.lanes)))
            return
        if a.op == "monitor":
            raise SystemExit(focus_monitor.run(a))
        if a.op in ("report", "delta", "resume", "checkpoint", "verify"):
            raise SystemExit(focus_work.run(a, work_root, installed))
        if a.op == "status":
            if not installed:
                parser.error("Use the optional meter installation for status.")
            import focus_meter
            print(focus_meter.status())
            advisory()
            report = ROOT / "signals.txt"
            if report.is_file():
                import time
                if 0 <= time.time() - report.stat().st_mtime < 300:
                    print(report.read_text()[:1200])
            return
        if a.op == "git-diff":
            try:
                focus_work.git_report(a, work_root, emit_page)
            except subprocess.CalledProcessError as exc:
                parser.error(f"Git failed with exit {exc.returncode}.")
            return
        if a.op == "check-page":
            raw = sys.stdin.buffer.read(32769)
            if len(raw) > 32768:
                parser.error("Page too large. Retry fresh with --full.")
            with focus_recovery.assist_book(work_root) as book:
                token = focus_recovery.check_page(raw, book)
                emit_page(dict(complete=True, receipt=token))
            return
        if a.op == "read-stats":
            with focus_recovery.assist_book(work_root) as book:
                emit_page(dict(counts=book.get("counts", {}), pending=len(book.get("pending", {}))))
            return
        if a.op == "ranges":
            with focus_recovery.ranges(a, work_root) as page:
                emit_page(page)
            if installed:
                advisory()
            return
        if a.op == "compare":
            full = ""
            result = focus_recovery.compare(a, work_root)
        elif a.op == "search":
            if a.offset < 0 or not a.literal:
                parser.error("Provide a literal and nonnegative offset.")
            full, result = search(a.path, a.literal, a.offset)
        else:
            if a.start < 1 or a.radius < 0 or a.match == "":
                parser.error("Invalid range or match.")
            if a.op == "read":
                with focus_recovery.assisted(a, work_root) as (full, result):
                    emit_page(result)
            else:
                full, result = excerpt(a.path, a.start, a.end, a.match, a.radius)
    except (ValueError, OSError, ImportError, sqlite3.Error) as e:
        parser.error(str(e))
    payload = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    if a.op != "read":
        print(payload, flush=True)
    if installed and a.op in ("read", "search"):
        advisory()
    if full and installed:
        try:
            import focus_meter
            focus_meter.record(a.op, full, payload)
        except Exception:
            pass  # A missing or busy local meter must never break the tool.


if __name__ == "__main__":
    main()
