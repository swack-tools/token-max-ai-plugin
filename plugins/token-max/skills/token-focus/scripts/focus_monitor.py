"""One local observer per immutable job attempt, shared across worktrees."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


PENDING = {"queued", "requested", "pending", "starting", "running", "in_progress"}
RESULT = {"success": 0, "failure": 1, "cancelled": 1, "timed_out": 1,
          "waiting": 3, "blocked": 3, "action_required": 3}


def add_command(sub):
    p = sub.add_parser("monitor", help="Watch an authorized read-only status probe")
    p.add_argument("job", help="Unique service, repository, run and attempt identifier")
    p.add_argument("--seconds", type=int, default=300)
    p.add_argument("--windows", type=int, default=1, help="Consecutive authorized windows")
    p.add_argument("probe", nargs=argparse.REMAINDER, help="-- followed by read-only argv")


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(json.dumps(data).encode())
    os.replace(tmp.name, path)


def observe(folder, args, previous):
    evidence = Path(tempfile.mkdtemp(dir=folder, prefix="watch-"))
    deadline = time.monotonic() + args.seconds * args.windows
    delay = 5
    polls = 0
    quiet = 0

    def finish(event, code):
        data = dict(event=event, state=previous, polls=polls, unchanged=quiet,
                    evidence=str(evidence), exit_code=code)
        save(evidence / "result.json", data)
        save(folder / "latest.json", data)
        print(json.dumps(data))
        return code

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return finish("window_elapsed", 124)
        polls += 1
        output = evidence / f"{polls}.out"
        with output.open("xb") as out, output.with_suffix(".err").open("xb") as err:
            try:
                result = subprocess.run(args.probe, stdin=subprocess.DEVNULL,
                                        stdout=out, stderr=err, timeout=min(30, remaining))
            except subprocess.TimeoutExpired:
                return finish("probe_timeout", 124)
            except OSError as exc:
                err.write(f"Probe launch error {exc.errno}\n".encode())
                return finish("probe_error", 2)
        with output.open("rb") as stream:
            raw = stream.read(129)
        state = raw.decode("ascii", "replace").strip()
        save(evidence / f"{polls}.json", dict(code=result.returncode, time=time.time()))
        if result.returncode or len(raw) > 128 or state not in PENDING | RESULT.keys():
            return finish("probe_error", 2)
        changed = previous is not None and previous != state
        previous = state
        if state in RESULT:
            return finish(state, RESULT[state])
        if changed:
            return finish("changed", 10)
        if polls > 1:
            quiet += 1
        time.sleep(max(0, min(delay, deadline - time.monotonic())))
        delay = min(delay * 2, 60)


def run(args):
    import fcntl
    if not args.job.strip() or args.windows < 1 or args.seconds < 1 or args.seconds * args.windows > 86400:
        raise ValueError("Use a unique job ID and a total duration of 1 to 86400 seconds.")
    folder = Path.home() / ".local/share/token-max-focus/observers" / hashlib.sha256(
        args.job.encode()).hexdigest()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    latest = folder / "latest.json"
    with (folder / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps(dict(event="already_observed", folder=str(folder))))
            return 75
        saved = json.loads(latest.read_text()) if latest.exists() else {}
        if not args.probe:
            if not saved:
                raise ValueError("No saved observation for this job.")
            print(json.dumps(dict(saved, snapshot=True)))
            return saved["exit_code"]
        return observe(folder, args, saved.get("state") if saved.get("state") in PENDING else None)


def wait_plan(rounds, lanes):
    """Each concurrent lane contains sequential waits in milliseconds."""
    if not 1 <= rounds <= 100 or not lanes:
        raise ValueError("Expected 1–100 rounds and at least one lane")
    durations = [[int(x) for x in lane.split(",")] for lane in lanes]
    if any(not 5000 <= ms <= 300000 for lane in durations for ms in lane):
        raise ValueError("Use 5000–300000 ms per empty-input wait")
    budget = rounds * max(map(sum, durations))
    if budget > 86400000:
        raise ValueError("Wait budget exceeds one day")
    return {"inner_ms": budget, "yield_time_ms": budget + 10000}


def observer_cell(ids, launches=0, watcher=False, batch=False):
    """Render a bounded Codex cell. Never accept shell text from a report."""
    if bool(ids) == bool(launches) or not 0 <= launches <= 16:
        raise ValueError("Provide existing session IDs or 1–16 independent launches")
    if len(set(ids)) != len(ids) or any(not 0 < i < 2**53 for i in ids):
        raise ValueError("Expected distinct positive safe session IDs")
    if batch and (watcher or (len(ids) or launches) < 2):
        raise ValueError("Batch only independent jobs, never a PR watcher")
    if watcher and (len(ids) or launches) != 1:
        raise ValueError("Observe one PR watcher at a time")
    waits = [300000] if watcher else [55000, 110000, 165000]
    launch = 30000 if launches else 0
    budget = wait_plan(1, [",".join(map(str, ([launch] if launch else []) + waits))])
    jobs = [None] * launches if launches else ids
    cell = ('// @exec: ' + json.dumps({"yield_time_ms": budget["yield_time_ms"]}) +
            '\nconst jobs = ' + json.dumps(jobs) + ';\n' +
            'const launch = ' + json.dumps(bool(launches)) + ';\n' +
            'const waits = ' + json.dumps(waits) + ';\n' + """
if (launch && jobs.some(cmd => typeof cmd !== "string" || !cmd.trim()))
  throw Error("Replace every null with an authorized independent command");
let pending = jobs.length, scheduled = false;
let seconds = 0, measured = true, windows = 0;
function measure(result) {
  const n = result.wall_time_seconds;
  if (!Number.isFinite(n) || n < 0) measured = false;
  else seconds += n;
}
await Promise.all(jobs.map(async (job, lane) => {
  let id = launch ? null : job;
  let silent = false;
  try {
    let result;
    if (launch) {
      result = await tools.exec_command({cmd:job, yield_time_ms:30000});
      measure(result);
      id = result.session_id;
    }
    for (const yield_time_ms of waits) {
      if (result && (result.exit_code != null || result.output ||
          !Number.isSafeInteger(id) || result.session_id !== id)) break;
      result = await tools.write_stdin({session_id:id, chars:"", yield_time_ms});
      measure(result);
    }
    if (waits.length === 1 && result.exit_code === 124 && measured && seconds >= 295) windows++;
    silent = result.exit_code === 0 && result.output === "" && result.session_id == null;
    text({lane, id, result});
  } catch (error) {
    measured = false;
    text({lane, id, error:String(error)});
  }
  // Share one notification for results ready in the same microtask turn.
  // No timer: a lone failure still surfaces while other jobs are running.
  if (--pending > 0 && !scheduled) {
    scheduled = true;
    await Promise.resolve();
    scheduled = false;
    if (pending > 0) await yield_control();
  }
}));
text("tm-observed-v1 " + (measured ? Math.round(seconds * 1000) : -1) + " " + windows);""")

    if batch:
        cell = cell.replace("--pending > 0", "--pending > 0 && !silent")
    if not launches:
        cell = cell[:cell.index("    if (launch) {")] + cell[cell.index("    for (const yield_time_ms"):]
    return cell


def continuation(cell, budget=340000, limit=None):
    """A host wait never starts, stops, or extends the underlying job."""
    if not cell.strip() or len(cell) > 256 or budget <= 0 or (limit is not None and limit <= 0):
        raise ValueError("Expected a live cell ID and positive millisecond budgets")
    duration = max(340000, budget)
    return {"cell_id": cell, "yield_time_ms": min(duration, limit) if limit else duration}
