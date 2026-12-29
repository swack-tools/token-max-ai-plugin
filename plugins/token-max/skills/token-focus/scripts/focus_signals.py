"""Opt-in, per-thread efficiency signals. Keep only counters and short-lived line hashes."""
import hashlib


def expire(state, now):
    cutoff = now - 3600
    for field in ("lines", "buckets"):
        state[field] = {k:v for k,v in state.get(field, {}).items()
                        if (v if field == "lines" else int(k)+60) > cutoff}


def bucket(state, t):
    return state.setdefault("buckets", {}).setdefault(str(int(t)//60*60), [0]*7)


def output(state, t, value):
    parts = [value] if isinstance(value, str) else [
        part.get("text", "") for part in value or [] if isinstance(part, dict)]
    row = bucket(state, t)
    seen = state.setdefault("lines", {})
    current = {}
    size = 0
    for part in parts:
        if not isinstance(part, str) or part.startswith("data:image/"):
            continue
        for line in part.splitlines():
            line = line.strip()
            if len(line) < 40 or len(line) > 8192:
                continue
            key = hashlib.sha256(line.encode()).hexdigest()[:24]
            if key in seen and t-seen[key] <= 3600:
                row[1] += len(line)
            current[key] = t
            size += len(line)
    row[0] += size
    row[2] += int(size >= 4000)
    seen.update(current)
    if len(seen) > 4096:
        state["lines"] = dict(sorted(seen.items(), key=lambda item:item[1])[-3072:])


def request(state, t, fresh, context):
    row = bucket(state, t)
    row[3] += 1
    if state.get("after", 0):
        row[4] += fresh
        state["after"] -= 1
    if context >= 100000:
        row[5] += 1
    row[6] = max(row[6], context)


def summarize(state, now):
    expire(state, now)
    rows = list(state["buckets"].values())
    return [sum(row[i] for row in rows) for i in range(6)] + [max((r[6] for r in rows),default=0)]


def hints(row):
    total, repeated, large, calls, recovery, high, peak = row
    result = []
    if total >= 20000 and repeated >= total/4:
        result.append("Compare changed lines with tm-focus delta")
    if large >= 8 or calls >= 100:
        result.append("Group independent checks with tm-focus verify")
    if high >= 5 or recovery >= 30000:
        result.append("Save a checkpoint at the next safe boundary")
    return result
