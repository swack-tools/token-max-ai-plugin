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


def wait_event(state, kind, payload):
    """Match a premature empty yield to the next resume. Retain no raw output."""
    import json
    import re
    if kind in ("function_call", "custom_tool_call"):
        previous = state.pop("pending", None)
        state.pop("call", None)
        raw = payload.get("input") or payload.get("arguments") or ""
        if not isinstance(raw, str):
            return None
        if payload.get("name") == "wait" and previous:
            try:
                args = json.loads(raw)
            except ValueError:
                return None
            if isinstance(args, dict) and args.get("cell_id") == previous[0]:
                return ("premature", *previous[1:])
        if payload.get("name") != "exec" or not payload.get("call_id"):
            return None
        outer = re.match(r'^\s*//\s*@exec:\s*(\{[^\n]*\})', raw)
        if not outer:
            return None
        try:
            timeout = json.loads(outer[1]).get("yield_time_ms")
        except ValueError:
            return None
        if not isinstance(timeout, (int, float)) or not 0 < timeout <= 2500:
            return None
        body = raw[outer.end():]
        waits = re.findall(r'write_stdin\s*\(\s*\{([^{}]+)\}', body)
        if waits and "exec_command" not in body and all(
                re.search(r'''["']?chars["']?\s*:\s*(?:""|'')''', w)
                and re.search(r'''["']?yield_time_ms["']?\s*:\s*[1-9]\d{4,}\b''', w)
                for w in waits):
            state["call"] = payload["call_id"]
    elif kind in ("function_call_output", "custom_tool_call_output"):
        if state.pop("call", None) != payload.get("call_id") or not payload.get("call_id"):
            return None
        value = payload.get("output")
        if isinstance(value, str):
            match = re.fullmatch(r"Script running with cell ID (\S+)\nWall time "
                                 r"(\d+(?:\.\d+)?) seconds\nOutput:\s*", value)
            if match and float(match[2]) < 3:
                state["pending"] = [match[1], 0, 0]
    elif kind == "token_count" and "pending" in state:
        usage = (payload.get("info") or {}).get("last_token_usage") or {}
        state["pending"][1:] = [usage.get("input_tokens", 0) - usage.get("cached_input_tokens", 0),
                                usage.get("output_tokens", 0)]
    elif kind == "compacted":
        # The running cell survives compaction. Only its matching resume counts.
        state.pop("call", None)
    return None


def polling_event(state, kind, payload):
    """Track empty returns resumed on the same cell, separately from wait_event."""
    import json
    import re
    if kind in ("function_call", "custom_tool_call"):
        pending = state.pop("empty", None)
        state.pop("active", None)
        name = payload.get("name")
        raw = payload.get("input") or payload.get("arguments") or ""
        cid = payload.get("call_id")
        if not isinstance(raw, str):
            return None
        if name == "exec" and cid:
            launch = bool(re.search(r"\bexec_command\s*\(", raw))
            state["active"] = [cid, None, launch]
        elif name == "wait":
            try:
                args = json.loads(raw)
            except ValueError:
                return None
            cell = args.get("cell_id") if isinstance(args, dict) else None
            if isinstance(cell, str) and cell:
                if cid:
                    state["active"] = [cid, cell, False]
                if pending and pending[0] == cell:
                    return pending[1]
    elif kind in ("function_call_output", "custom_tool_call_output"):
        active = state.get("active")
        if not active or active[0] != payload.get("call_id"):
            return None
        del state["active"]
        value = payload.get("output")
        if not isinstance(value, str):
            return None
        match = re.fullmatch(r"Script running with cell ID (\S+)\nWall time "
                             r"(\d+(?:\.\d+)?) seconds\nOutput:\s*", value)
        if match:
            cell, elapsed = match.groups()
            if active[1] == cell:
                state["empty"] = [cell, "short_resume" if float(elapsed) < 3 else "resume"]
            elif active[2] and float(elapsed) < 3:
                state["empty"] = [cell, "launch"]
    elif kind in ("task_complete", "turn_aborted"):
        state.clear()
    return None


def polling_summary(requests, launches, short, long):
    """One rolling hour for one session. Candidates are not verified waste."""
    total = launches + short + long
    return dict(launch=launches, short_resume=short, resume=long,
                per_100=round(100 * total / requests, 2) if requests else None,
                alert=launches + short >= 5 or long >= 5)


def polling_dashboard(rows, candidates, now):
    """Aggregate five-minute buckets by session, matching the usage dashboard."""
    from collections import Counter
    requests = Counter()
    totals = {}
    end = now // 300 * 300
    for timestamp, session, count in rows:
        if end - 3300 <= timestamp <= end:
            requests[session] += count
    for timestamp, session, launch, short, long in candidates:
        if end - 3300 <= timestamp <= end:
            counts = totals.setdefault(session, [0, 0, 0])
            for index, value in enumerate((launch, short, long)):
                counts[index] += value
    return {session: polling_summary(requests[session], *totals.get(session, [0]*3))
            for session in requests.keys() | totals.keys()}
