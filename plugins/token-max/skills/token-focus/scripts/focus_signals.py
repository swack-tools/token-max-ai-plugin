"""Opt-in, per-thread efficiency signals. Keep only counters and short-lived line hashes."""
import hashlib


def _expire_reset(state, now):
    # Preserve the reminder identity and cumulative usage across idle periods.
    if "reset_at" in state and now - state["reset_at"] >= 3600:
        for key in ("reset_at", "after", "before", "reset_images"):
            state.pop(key, None)


def expire(state, now):
    _expire_reset(state, now)
    cutoff = now - 3600
    if "image_seen" in state:
        state["image_seen"] = {k:v for k,v in state["image_seen"].items() if cutoff < v <= now}
    for field in ("lines", "buckets", "detail", "resets"):
        state[field] = {k:v for k,v in state.get(field, {}).items()
                        if (v if field in ("lines", "resets") else int(k)+60) > cutoff}
    if "before" in state:
        state["before"] = {k:1 for k in state["before"] if k in state["lines"]}


def bucket(state, t):
    return state.setdefault("buckets", {}).setdefault(str(int(t)//60*60), [0]*7)


def _add(state, t, **values):
    values_by_minute = state.setdefault("detail", {}).setdefault(str(int(t)//60*60), {})
    for name, amount in values.items():
        values_by_minute[name] = values_by_minute.get(name, 0) + amount


def _usage(value):
    if isinstance(value, dict):
        i, c, o = (value.get(k) for k in ("input_tokens", "cached_input_tokens", "output_tokens"))
        if all(type(n) is int for n in (i, c, o)) and 0 <= c <= i and o >= 0:
            return i-c, o, i
    return None


def _request_usage(info):
    """A restore marker can carry a positive total with no new input or output."""
    usage = _usage(info.get("last_token_usage")) if isinstance(info, dict) else None
    # The third component includes cached input. Fully cached calls still count.
    return usage if usage and any(usage) else None


def compacted(state, t, payload):
    """The embedded summary is separate from the next two ordinary requests."""
    rid = payload.get("compaction_response_id")
    unique = isinstance(rid, str) and bool(rid)
    identity = rid if unique else str(payload.get("window_id") or t)
    window = hashlib.sha256(identity.encode()).hexdigest()[:24]
    resets = state.setdefault("resets", {})
    if window in resets:
        return
    resets[window] = t
    if len(resets) > 256:
        del resets[next(iter(resets))]
    state.update(window=window, reset_at=t, after=2, before=dict.fromkeys(state.get("lines", {}), 1))
    state.pop("current", None)
    history = payload.get("replacement_history")
    images = 0
    for entry in history if isinstance(history, list) else ():
        if isinstance(entry, dict):
            for field in ("content", "output"):
                parts = entry.get(field)
                if isinstance(parts, list):
                    images += sum(isinstance(x, dict) and x.get("type") in ("input_image", "image")
                                  for x in parts)
    state["reset_images"] = images
    _add(state, t, resets=1, retained_images=images, media_resets=int(images > 0))
    latest = payload.get("latest_token_usage_record")
    if unique and isinstance(latest, dict) and latest.get("response_id") == rid:
        usage = _usage(latest.get("usage"))
        if usage:
            _add(state, t, summaries=1, summary_input=usage[0], summary_output=usage[1])


def recovery(state, now):
    """Aggregate independent observations, never add them to usage totals."""
    expire(state, now)
    result = dict.fromkeys(("resets", "summaries", "summary_input", "summary_output",
                            "first", "second", "first_count", "second_count",
                            "cross", "early", "truncated", "truncated_measured",
                            "truncated_repeated"), 0)
    for row in state["detail"].values():
        for k in result:
            result[k] += row.get(k, 0)
    return result


def observe(state, t, event_type, payload, since=None, previous=None):
    """Process a single thread in log order. Never mix the two usage streams."""
    kind = payload.get("type")
    recent = since is None or t > since
    if not recent and kind != "token_count":
        return
    if event_type == "compacted":
        compacted(state, t, payload)
    elif kind in ("function_call_output", "custom_tool_call_output"):
        output(state, t, payload.get("output"))
    elif kind == "token_count":
        info = payload.get("info")
        if not isinstance(info, dict):
            return
        total = info.get("total_token_usage")
        count = total.get("total_tokens") if isinstance(total, dict) else None
        usage = _request_usage(info)
        if usage and type(count) is int and count > 0 and count != state.get("total"):
            # A meter upgrade can start mid-file with just the old cumulative vector.
            same = "total" not in state and previous == [
                total.get(k) for k in ("input_tokens", "cached_input_tokens", "output_tokens")]
            state["total"] = count
            if recent and not same:
                request(state, t, usage[0], usage[2])


def _transport_warning(text):
    # Serialized source can quote the diagnostic verbatim.
    return any(line.lstrip().startswith("Warning: truncated output") for line in text.split("\n"))


def output(state, t, value):
    if not isinstance(value, (str, list)):
        return
    _expire_reset(state, t)
    if isinstance(value, list):
        for part in value:
            if not isinstance(part, dict) or part.get("type") not in ("input_image", "image"):
                continue
            url = part.get("image_url")
            if not isinstance(url, str) or not url.startswith("data:image/"):
                continue
            key = hashlib.sha256(url.encode("utf8", "replace")).hexdigest()[:32]
            seen = state.setdefault("image_seen", {})
            prior = seen.pop(key, None)
            _add(state, t, images=1, large_images=int(len(url) >= 262144),
                 duplicate_images=int(prior is not None and 0 <= t-prior < 3600))
            seen[key] = t
            if len(seen) > 128:
                del seen[next(iter(seen))]
    parts = [value] if isinstance(value, str) else [
        part.get("text", "") for part in value or [] if isinstance(part, dict)]
    if any(isinstance(part, str) and '"assisted_read":1' in part for part in parts):
        evidence = {}
        read_evidence(evidence, "\n".join(x for x in parts if isinstance(x, str)))
        _add(state, t, **evidence)
    row = bucket(state, t)
    repeated_before = row[1]
    seen = state.setdefault("lines", {})
    current = {}
    size = cross = 0
    before = state.get("before", {})
    truncated = False
    for part in parts:
        if not isinstance(part, str) or part.startswith("data:image/"):
            continue
        truncated |= _transport_warning(part)
        for line in part.splitlines():
            line = line.strip()
            if len(line) < 40 or len(line) > 8192:
                continue
            key = hashlib.sha256(line.encode()).hexdigest()[:24]
            if key in seen and 0 <= t-seen[key] <= 3600:
                row[1] += len(line)
                if key in before:
                    cross += len(line)
            current[key] = t
            size += len(line)
    row[0] += size
    row[2] += int(size >= 4000)
    if truncated or cross:
        early = cross if 0 <= t-state.get("reset_at", t) < 300 else 0
        # A truncation marker can follow the repeated text in another part.
        # Keep coverage distinct for minute buckets written by older versions.
        _add(state, t, cross=cross, early=early, truncated=int(truncated),
             truncated_measured=int(truncated),
             truncated_repeated=row[1] - repeated_before if truncated else 0)
    for key in current:
        before.pop(key, None)
    seen.update(current)
    if len(seen) > 4096:
        state["lines"] = dict(sorted(seen.items(), key=lambda item:item[1])[-3072:])
        if before:
            state["before"] = {k:1 for k in before if k in state["lines"]}


def request(state, t, fresh, context):
    _expire_reset(state, t)
    row = bucket(state, t)
    state["current"] = [t, context]
    _add(state, t, fresh_input=fresh, measured_requests=1)
    # Count individual spikes even when many small calls dilute the mean.
    if fresh >= 20000:
        _add(state, t, high_requests=1, high_fresh=fresh,
             high_recovery=int(bool(state.get("after", 0))))
    if state.get("after", 0):
        _add(state, t, recovery_input=fresh)
        if state["after"] == 2:
            # Join media and cache evidence only within the same reset.
            cold = fresh >= 20000 and fresh * 2 >= context
            _add(state, t, first_context=context, first_fresh=fresh, measured_first=1,
                 cold=int(cold), cold_fresh=fresh if cold else 0,
                 cold_media=int(cold and bool(state.get("reset_images"))))
            state["last_retained"] = [t, context]
    row[3] += 1
    if state.get("after", 0):
        stage = "first" if state["after"] == 2 else "second"
        _add(state, t, **{stage:fresh, stage+"_count":1})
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
        result.append("Inspect large inputs and recovery after compaction")
    return result


def _cell_text(value):
    """Retain the cell header but never mistake extra content for silence."""
    if isinstance(value, list) and value and isinstance(value[0], dict):
        first = value[0].get("text")
        if isinstance(first, str) and value[0].get("type") in ("input_text", "text", "output_text"):
            return first + (" [content]" if len(value) > 1 else "")
    return value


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
            if isinstance(args, dict) and not args.get("terminate") and args.get("cell_id") == previous[0]:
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
        value = _cell_text(payload.get("output"))
        if isinstance(value, str):
            match = re.fullmatch(r"Script running with cell ID (\S+)\nWall time "
                                 r"(\d+(?:\.\d+)?) seconds\nOutput:\s*", value)
            if match and float(match[2]) < 3:
                state["pending"] = [match[1], 0, 0]
    elif kind == "token_count" and "pending" in state:
        usage = _request_usage(payload.get("info"))
        if usage:
            state["pending"][1:] = usage[:2]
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
            if isinstance(cell, str) and cell and not args.get("terminate"):
                if cid:
                    state["active"] = [cid, cell, False]
                if pending and pending[0] == cell:
                    return pending[1]
    elif kind in ("function_call_output", "custom_tool_call_output"):
        active = state.get("active")
        if not active or active[0] != payload.get("call_id"):
            return None
        del state["active"]
        value = _cell_text(payload.get("output"))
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


def loop_risk(source):
    """Conservative hint for literal counted loops and open-ended empty waits."""
    import json
    import re
    if "write_stdin" not in source:
        return False
    outer = re.match(r'^\s*//\s*@exec:\s*(\{[^\n]*\})', source)
    try:
        limit = json.loads(outer[1]).get("yield_time_ms", 30000) if outer else 30000
    except ValueError:
        return False
    if not isinstance(limit, (float, int)):
        return False
    wait = re.search(r'write_stdin\s*\(\s*\{([^{}]{1,1024})\}', source)
    if not wait or not re.search(r"""["']?chars["']?\s*:\s*(?:""|'')""", wait[1]):
        return False
    duration = re.search(r"""["']?yield_time_ms["']?\s*:\s*(\d{1,6})\b""", wait[1])
    prefix = source[max(0, wait.start()-1024):wait.start()]
    field = re.search(r"""\byield_time_ms\b["']?\s*(?::\s*(\w+))?\s*(?:,|$)""", wait[1])
    if not field:
        return False
    key = field[1] or "yield_time_ms"
    def literal(name, pattern):
        found = re.search(r'\b(?:let|const|var)\s+' + re.escape(name) +
                          r'\s*=\s*(' + pattern + r')\s*;', prefix)
        return found[1] if found else ""
    array = r'\[\s*\d{1,6}(?:\s*,\s*\d{1,6}){0,99}\s*\]'
    adaptive = re.search(r'for\s*\(\s*(?:const|let|var)\s+' + re.escape(key) +
                         r'\s+of\s+(' + array + r'|\w+)\s*\)[^}]*$', prefix)
    launch = re.search(r'exec_command\s*\(\s*\{[^{}]*?yield_time_ms\s*:\s*(\d+)\b', prefix)
    overhead = 10000 + (int(launch[1]) if launch else 0)
    if adaptive:
        values = adaptive[1] if adaptive[1].startswith("[") else literal(adaptive[1], array)
        if values:
            return sum(map(int, re.findall(r'\d+', values))) + overhead > limit
    ms = duration[1] if duration else literal(key, r'\d{1,6}')
    if not ms:
        return False
    loop = re.search(r'for\s*\(\s*(?:let|var)\s+(\w+)\s*=\s*0\s*;\s*\1\s*<\s*'
                     r'(\d{1,6})\s*;\s*(?:\1\+\+|\+\+\1)\s*\)[^}]*$', prefix)
    if loop:
        return int(loop[2]) * int(ms) + overhead > limit
    return bool(re.search(r'while\s*\([^)]{0,180}\b(?:session_id|true)\b',
                          source[max(0, wait.start()-256):wait.end()+256]))


def observer_event(state, kind, payload, now, rollout):
    """Process ordered Codex records per thread. Keep opaque IDs and timing only."""
    import json
    import re
    if kind in ("task_complete", "turn_aborted"):
        state.clear()
        return None
    if kind not in ("function_call", "custom_tool_call", "function_call_output",
                    "custom_tool_call_output"):
        return None
    cid = payload.get("call_id")
    if not isinstance(cid, str) or not cid:
        return None
    calls = state.setdefault("calls", {})
    cells = state.setdefault("cells", {})
    for table in (calls, cells):
        while len(table) > 128:
            del table[next(iter(table))]
    if kind.endswith("_output"):
        record = calls.pop(cid, None)
        raw_output = payload.get("output")
        value = _cell_text(raw_output)
        if not record or not isinstance(value, str):
            return None
        match = re.match(r"Script running with cell ID (\S+)\nWall time "
                         r"(\d+(?:\.\d+)?) seconds\nOutput:(.*)\Z", value, re.S)
        if not match:
            if record.get("measured") and value.startswith("Script completed"):
                tail = raw_output[-1] if isinstance(raw_output, list) else value
                if isinstance(tail, dict):
                    tail = tail.get("text")
                marker = re.search(r"(?:^|\n)tm-observed-v1 (-?\d{1,12}) ([01])\s*\Z", tail or "") if isinstance(tail, str) else None
                if marker:
                    return dict(event="sample", phase="new" if record["start"] >= rollout else "inherited",
                                ms=int(marker[1]), windows=int(marker[2]), wakes=record.get("wakes", 0))
            return None
        cell, elapsed, output = match.groups()
        if record["cell"] and record["cell"] != cell:
            return None
        record["cell"] = cell
        if output.strip():
            record.update(streak=0, empty=None)
        else:
            record["empty"] = "resume" if record["continued"] else "initial"
            record["seconds"] = float(elapsed)
        cells[cell] = record
        return None
    raw = payload.get("input") or payload.get("arguments") or ""
    if not isinstance(raw, str):
        return None
    name = payload.get("name")
    if name == "exec":
        work = "exec_command" in raw or ("write_stdin" not in raw and "load(" in raw)
        state["sequence"] = state.get("sequence", 0) + int(work)
        risk = loop_risk(raw)
        calls[cid] = dict(start=now, measured="tm-observed-v1 " in raw and "write_stdin" in raw, sequence=state["sequence"], launch=work, cell=None, streak=0, continued=False, risk=risk)
        if risk:
            return dict(event="loop", phase="new" if now >= rollout else "before")
    elif name == "wait":
        try:
            args = json.loads(raw)
        except ValueError:
            return None
        cell = args.get("cell_id") if isinstance(args, dict) else None
        if not isinstance(cell, str) or not cell:
            return None
        if args.get("terminate"):
            cells.pop(cell, None)
            return None
        record = cells.pop(cell, dict(start=None, cell=cell, streak=0, risk=False))
        record["continued"] = True
        calls[cid] = record
        event = record.pop("empty", None)
        if event:
            record["wakes"] = record.get("wakes", 0) + 1
            if record.get("boundary") != rollout and (record["start"] or 0) < rollout <= now:
                record.update(streak=0, boundary=rollout)
            if event == "resume":
                record["streak"] += 1
            start = record["start"]
            phase = ("before" if now < rollout else "unknown" if start is None else
                     "inherited" if start < rollout else "new")
            overlap = (event == "initial" and record.get("launch", False) and
                       record["sequence"] < state.get("sequence", 0))
            return dict(event=event, overlap=overlap, phase=phase, seconds=record["seconds"],
                        streak=record["streak"], risk=record["risk"])
    return None


def observer_summary(events):
    """Keep inherited streaks separate. Rate uses matched completed plans only."""
    counts = dict(before=0, inherited=0, unknown=0, new=0, initial=0, resume=0,
                  fast=0, overlap=0, loops=0, peak=0, inherited_peak=0,
                  watch_windows=0, measured_ms=0, measured_wakes=0, samples=0)
    for event in events:
        phase = event["phase"]
        if event["event"] == "sample":
            if phase == "new":
                counts["watch_windows"] += event["windows"]
                if event["ms"] > 0:
                    counts["samples"] += 1
                    counts["measured_ms"] += event["ms"]
                    counts["measured_wakes"] += event["wakes"]
            continue
        if event["event"] == "loop":
            counts["loops"] += int(phase == "new")
            continue
        counts[phase] += 1
        if phase == "inherited":
            counts["inherited_peak"] = max(counts["inherited_peak"], event["streak"])
        if phase == "new":
            counts[event["event"]] += 1
            counts["fast"] += int(event["seconds"] < 3)
            counts["overlap"] += int(event["seconds"] < 3 and event.get("overlap", False))
            counts["peak"] = max(counts["peak"], event["streak"])
    counts["per_job_hour"] = (round(3600000 * counts["measured_wakes"] / counts["measured_ms"], 2)
                              if counts["measured_ms"] else None)
    counts["inherited_alert"] = counts["inherited_peak"] >= 3
    counts["alert"] = bool(counts["loops"] or counts["fast"] - counts["overlap"] >= 5 or counts["peak"] >= 3)
    return counts


def rollout_evidence(state, payload):
    """Keep delivery, catalog availability, and reported runtime versions distinct."""
    import re
    role = payload.get("role")
    if role in ("developer", "user"):
        for part in payload.get("content") or []:
            if not isinstance(part, dict) or not isinstance(part.get("text"), str):
                continue
            text = part["text"]
            if role == "developer" and "skills" in text:
                match = re.search(r"/token-max/(\d+\.\d+\.\d+)/skills\b", text)
                if match:
                    state["catalog"] = match[1]
            if role == "user" and "AGENTS.md instructions" in text and "Default to observeJobs" in text:
                state["policy"] = True
            if (role == "user" and "AGENTS.md instructions" in text
                    and "tm-focus ranges KEY" in text and "tm-focus compare BASELINE" in text):
                state["recovery_policy"] = True
            if role == "user" and "AGENTS.md instructions" in text and "tm-focus read-stats" in text:
                state["assist_policy"] = True
    elif payload.get("type") in ("function_call_output", "custom_tool_call_output"):
        output = payload.get("output")
        if isinstance(output, list):
            output = "\n".join(item["text"] for item in output
                               if isinstance(item, dict) and isinstance(item.get("text"), str))
        if isinstance(output, str):
            read_evidence(state, output)
            match = re.search(r"(?m)^prkit (\d+\.\d+\.\d+) \(Token Max\) · Made by swack-tools$",
                              output)
            if match:
                state["runtime"] = match[1]


def read_evidence(state, output):
    """Count complete structured read results only. Never persist text or receipts."""
    import json
    if '"assisted_read":1' not in output:
        return
    warned = _transport_warning(output)
    for line in output.split("\n"):
        if not line.startswith('{"assisted_read":1,'):
            continue
        reason = "read_malformed"
        try:
            if len(line) > 32768:
                raise ValueError
            page = json.loads(line)
            if "stamp" in page:
                reason = "read_damaged"
                stamp = page.pop("stamp")
                body = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
                expected = hashlib.sha256(body.encode()).hexdigest()[:16]
                if (stamp != expected
                        or line != body[:-1] + ',"stamp":"' + expected + '"}'):
                    raise ValueError
            elif warned:
                reason = "read_unsealed"
                raise ValueError
            reason = "read_invalid"
            lo, hi = page["start"], page["through"]
            spans = page.get("reused", [])
            if not (isinstance(page["text"], str) and isinstance(spans, list)
                    and type(lo) is int and type(hi) is int and 1 <= lo <= hi <= 1048576):
                raise ValueError
            # Count requested positions only. A gap between bundled spans is not a row.
            ranges = page.get("ranges", [[lo, hi]])
            if not isinstance(ranges, list) or not ranges or len(ranges) > 16:
                raise ValueError
            last, count = lo-1, 0
            for a, b in ranges:
                if type(a) is not int or type(b) is not int or not last < a <= b <= hi:
                    raise ValueError
                count += b-a+1
                last = b
            if ranges[0][0] != lo or last != hi:
                raise ValueError
            last, used = lo-1, 0
            for a, b in spans:
                if type(a) is not int or type(b) is not int or not last < a <= b <= hi:
                    raise ValueError
                if not any(x <= a <= b <= y for x, y in ranges):
                    raise ValueError
                used += b-a+1
                last = b
            repeat = page.get("overlap_lines", 0)
            if type(repeat) is not int or not 0 <= repeat <= count-used:
                raise ValueError
            if page.get("compact"):
                if used or count != hi-lo+1 or len(page["text"].splitlines()) != count:
                    raise ValueError
            elif page["text"].count("\n") != count-used:
                raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError):
            state[reason] = state.get(reason, 0) + 1
            state["read_uncertain"] = state.get("read_uncertain", 0) + 1
            continue
        if page.get("compact"):
            state["compact_complete"] = state.get("compact_complete", 0) + 1
        if warned:
            state["intact_siblings"] = state.get("intact_siblings", 0) + 1
        if page.get("numeric") is True and page.get("slice") is True:
            state["numeric_complete"] = state.get("numeric_complete", 0) + 1
        if page.get("slice"):
            state["slice_complete"] = state.get("slice_complete", 0) + 1
        for key, value in (("read_pages", 1), ("read_overlap", repeat),
                           ("read_reused", used), ("read_fallback", int("fallback" in page))):
            state[key] = state.get(key, 0) + value

def pressure(state, now, limit=None):
    """Report only observed input. Never infer a provider charge or change settings."""
    expire(state, now)
    keys = ("numeric_complete", "read_malformed", "read_damaged", "read_unsealed", "read_invalid",
            "truncated_repeated", "cold_fresh", "cold_media", "retained_images", "media_resets", "intact_siblings", "read_uncertain", "read_pages", "slice_complete", "compact_complete",
            "high_requests", "high_fresh", "high_recovery", "measured_requests", "fresh_input", "recovery_input", "cold", "first_context",
            "first_fresh", "measured_first", "images", "large_images", "duplicate_images")
    totals = {k: sum(row.get(k, 0) for row in state["detail"].values()) for k in keys}
    recent = sum(0 <= now-t < 1800 for t in state.get("resets", {}).values())
    stamp, retained = state.get("last_retained", (0, 0))
    if not 0 <= now-stamp < 3600:
        retained = 0
    alerts = []
    if type(limit) is int and limit > 0 and retained * 10 > limit * 7:
        alerts.append("High retained context")
    if totals["media_resets"] >= 2:
        alerts.append("Images retained across resets. Check saved evidence before resending.")
    if recent >= 3:
        alerts.append("Frequent resets")
    if totals["recovery_input"] * 10 > totals["fresh_input"] * 3:
        alerts.append("High recovery share")
    if totals["cold"] >= 2:
        alerts.append(f'Repeated low cache hits. {totals["cold_fresh"]:,} uncached first-request '
                      f'tokens across {totals["cold"]} cold resets ({totals["cold_media"]} with images). '
                      'Checkpoint once when safe. Verify handoff and authorization before changing threads.')
    if totals["read_uncertain"]:
        alerts.append("{read_uncertain} uncertain pages ({read_malformed} malformed, {read_damaged} "
                      "checksum failures, {read_unsealed} unsealed, {read_invalid} invalid). "
                      "Retry separately with --full --page-bytes 1200.".format(**totals))
    if totals["truncated_repeated"] >= 10000:
        alerts.append("Repeated clipped output. Use report --auto for stable nonsensitive reports. "
                      "Inspect raw failures and complete evidence for reviews.")
    if totals["high_requests"]:
        alerts.append("High uncached input: {high_requests} requests at 20k+ "
                      "({high_recovery} recovery, {high_fresh:,} fresh tokens total)".format(**totals))
    if totals["duplicate_images"] or totals["large_images"]:
        alerts.append("Check image evidence")
    return dict(**totals, recent=recent, retained=retained, alerts=alerts)


def configured_limit():
    import os
    from pathlib import Path
    try:
        import tomllib
        root = Path(os.getenv("CODEX_HOME") or Path.home()/".codex")
        with (root/"config.toml").open("rb") as stream:
            config = tomllib.load(stream)
        value = config.get("model_auto_compact_token_limit")
        if type(value) is int and value > 0 and config.get("model_auto_compact_token_limit_scope") == "total":
            return value
    except (ImportError, OSError, ValueError):
        pass
    return None
