#!/usr/bin/env python3
import argparse, datetime, fcntl, hashlib, json, os, re, sqlite3, stat, time
from pathlib import Path
from contextlib import closing
from wire import fields

os.umask(0o077)
B = Path(__file__).resolve().parent
H = Path.home()
MAX_SAMPLE = 1_048_576
_ENC_STATE = {"loaded": False, "enc": None}
_RE_REPEAT = re.compile(r"(.)\1{4095}")
_RE_HEREDOC = re.compile(r"<<-?[ \t]*['\"]?([A-Za-z_]\w*)['\"]?[^\n]*\n.*?\n[ \t]*\1(?=[ \t]*(?:\n|$))", re.S)
_RE_JS_EXEC = re.compile(
    r"""(?:tools\.exec_command\s*\(\s*\{\s*cmd\s*:|eval\s*\(\s*load\s*\([^)]*\)\s*\)\s*\()\s*(`(?:\\.|[^`\\])*`|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")""",
    re.S,
)
_RE_SHELL_ASSIGN = re.compile(r"^([A-Za-z_]\w*)=(.*)$", re.S)
_RE_SED_PRINT = re.compile(r"^(\d+),(\d+|\$)p$")
_RE_SHORT_NUM = re.compile(r"^-(\d+)$")
_RE_QUIET_LOG = re.compile(r"logs=(/[^\s\"'\\]+/\.codex/quiet-logs/[^\s\"'\\]+)")
_RE_TRUNC_JSON = re.compile(r'"original_token_count"\s*:\s*(\d+)\s*,\s*"output"\s*:\s*"((?:\\.|[^"\\])*)"')
_RE_TRUNC_WARN = re.compile(r"Warning: truncated output \(original token count: (\d+)\)")
_RE_RUNNING_SHELL = re.compile(r'Process running with session ID\b|"session_id"\s*:\s*\d+')
_RE_NONZERO_EXIT = re.compile(r'"exit_code"\s*:\s*[1-9]\d*|Process exited with code [1-9]\d*')
_EXEC_TOOLS = frozenset({"exec", "exec_command", "shell", "shell_command", "local_shell", "bash", "container.exec"})
_PRKIT_OK_KEYS = frozenset({"head", "state", "version", "current", "items", "target", "actor", "changed", "ok", "timeout", "unchanged", "merged", "threads", "ci", "codex"})
_SKIP_ASSIGN_KEYS = frozenset({"cmd", "max_output_tokens", "yield_time_ms", "session_id", "offset", "limit", "radius"})
_SHELL_PREFIX_KW = frozenset({"do", "then", "else", "elif", "time", "nice", "nohup", "command"})
_SEARCH_VAL_FLAGS = frozenset({
    "-e", "-f", "-m", "-A", "-B", "-C", "-g", "-t", "-T", "-j", "-M", "-r",
    "--regexp", "--file", "--glob", "--iglob", "--type", "--type-not",
    "--max-count", "--max-depth", "--threads", "--pre", "--encoding",
    "--max-columns", "--color", "--colors", "--replace",
    "--context-separator", "--path-separator",
})


def key(s):
    return hashlib.sha256(str(s).encode()).digest()[:16]


def encoder():
    if _ENC_STATE["loaded"]:
        return _ENC_STATE["enc"]
    _ENC_STATE["loaded"] = True
    cache_dir = None
    for cand in (
        B / "cache",
        Path(__file__).resolve().parent / "cache",
        H / ".local/share/token-max-meter/cache",
    ):
        try:
            if cand.is_dir() and any(p.is_file() for p in cand.iterdir()):
                cache_dir = cand
                break
        except OSError:
            continue
    if cache_dir is None:
        return None
    try:
        import tiktoken, tiktoken.load

        os.environ["TIKTOKEN_CACHE_DIR"] = str(cache_dir)
        orig_read = tiktoken.load.read_file

        def offline(*args, **kwargs):
            raise ValueError("offline")

        tiktoken.load.read_file = offline
        try:
            _ENC_STATE["enc"] = tiktoken.get_encoding("o200k_base")
        finally:
            tiktoken.load.read_file = orig_read
    except Exception:
        _ENC_STATE["enc"] = None
    return _ENC_STATE["enc"]


def count_tokens(text):
    if (
        not isinstance(text, str)
        or not text
        or len(text) > MAX_SAMPLE
        or "\x00" in text
        or _RE_REPEAT.search(text)
    ):
        return None
    enc = encoder()
    if enc is None:
        return None
    try:
        return len(enc.encode_ordinary(text))
    except Exception:
        return None


def read_local_text(path_str):
    if not isinstance(path_str, str) or not path_str:
        return None, None
    try:
        st = os.stat(path_str)
        if not stat.S_ISREG(st.st_mode) or not (0 < st.st_size <= MAX_SAMPLE):
            return None, None
        with open(path_str, "rb") as fh:
            raw = fh.read(MAX_SAMPLE + 1)
        if len(raw) > MAX_SAMPLE or b"\x00" in raw:
            return None, None
        txt = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None, None
    tok = count_tokens(txt)
    if tok is None:
        return None, None
    return txt, tok


def has_recent_baseline(d, ref, t):
    return (
        d.execute(
            "select 1 from pairs where ref=? and t between ? and ? and op like 'focus-%' and full>0 limit 1",
            (ref, t - 900, t + 5),
        ).fetchone()
        is not None
    )


def record_auto_pair(
    d,
    t,
    op,
    phase_name,
    client,
    sid,
    digest_seed,
    full_tok,
    sent_tok,
    ref=None,
    n=1,
    dedup_ref=True,
):
    if (
        full_tok is None
        or sent_tok is None
        or full_tok < 0
        or sent_tok < 0
    ):
        return False
    digest = key(("auto", client, sid, digest_seed))
    if d.execute("select 1 from attribution where digest=? limit 1", (digest,)).fetchone():
        return False
    if dedup_ref and ref is not None and op.startswith("focus-"):
        if has_recent_baseline(d, ref, t):
            baseline, paged = 0, 1
        else:
            baseline, paged = full_tok, 0
    else:
        baseline = full_tok
        paged = 1 if (ref is not None and op.startswith("focus-") and baseline == 0) else 0
    cur = d.execute(
        "insert into pairs values(?,?,?,?,?,?,?,?)",
        (t, op, phase_name, ref, baseline, sent_tok, paged, n),
    )
    d.execute(
        "insert into attribution values(?,?,?,?)",
        (cur.lastrowid, client, sid, digest),
    )
    return True


def _flatten_output(result):
    if isinstance(result, list):
        return "".join(
            item.get("text", "")
            for item in result
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        )
    if isinstance(result, str):
        return result
    return "" if result is None else str(result)


def _extract_codex_cmd(raw_args, default_cwd):
    obj = None
    if isinstance(raw_args, dict):
        obj = raw_args
    elif isinstance(raw_args, str) and raw_args.lstrip().startswith("{"):
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                obj = parsed
        except (ValueError, TypeError):
            obj = None
    if obj is not None:
        cwd = default_cwd
        for ck in ("workdir", "cwd"):
            if isinstance(obj.get(ck), str) and obj[ck]:
                cwd = obj[ck]
                break
        if isinstance(obj.get("cmd"), str):
            return obj["cmd"], cwd
        cmd_val = obj.get("command")
        if isinstance(cmd_val, str):
            return cmd_val, cwd
        if isinstance(cmd_val, list) and cmd_val:
            if (
                len(cmd_val) >= 3
                and isinstance(cmd_val[1], str)
                and cmd_val[1] in ("-c", "-lc")
                and isinstance(cmd_val[2], str)
            ):
                return cmd_val[2], cwd
            return " ".join(str(x) for x in cmd_val), cwd
        return (raw_args if isinstance(raw_args, str) else json.dumps(obj)), cwd
    return ("" if raw_args is None else str(raw_args)), default_cwd


def _unwrap_shell_script(cmd):
    if not isinstance(cmd, str) or not cmd:
        return ""
    if "tools.exec_command" not in cmd and "eval(load(" not in cmd:
        if cmd.lstrip().startswith("store("):
            return ""
        return cmd
    chunks = []
    for m in _RE_JS_EXEC.finditer(cmd):
        lit = m.group(1)
        body = lit[1:-1]
        if lit[0] == "`":
            body = body.replace("\\`", "`").replace("\\$", "$")
        else:
            body = (
                body.replace("\\n", "\n")
                .replace("\\'", "'")
                .replace('\\"', '"')
                .replace("\\\\", "\\")
            )
        chunks.append(body)
    return "\n".join(chunks)


def _strip_leading_assigns_and_env(argv):
    assigns = []
    i = 0
    while i < len(argv):
        w = argv[i]
        m = _RE_SHELL_ASSIGN.match(w)
        if m:
            assigns.append((m.group(1), m.group(2)))
            i += 1
            continue
        break
    while i < len(argv) and os.path.basename(argv[i]) == "env":
        i += 1
        while i < len(argv):
            w = argv[i]
            if w == "-i":
                i += 1
                continue
            if w == "-u" and i + 1 < len(argv):
                i += 2
                continue
            m = _RE_SHELL_ASSIGN.match(w)
            if m:
                assigns.append((m.group(1), m.group(2)))
                i += 1
                continue
            break
    return assigns, argv[i:]


def _lex_shell_commands(script, depth=0):
    if not isinstance(script, str) or not script:
        return []
    cleaned = _RE_HEREDOC.sub("", script)
    tokens = []
    i, n = 0, len(cleaned)
    buf = []
    in_word = False
    while i < n:
        ch = cleaned[i]
        if ch == "\\":
            in_word = True
            if i + 1 < n and cleaned[i + 1] != "\n":
                buf.append(cleaned[i + 1])
            i += 2
            continue
        if ch == "'":
            in_word = True
            j = cleaned.find("'", i + 1)
            if j == -1:
                return None
            buf.append(cleaned[i + 1:j])
            i = j + 1
            continue
        if ch == '"':
            in_word = True
            i += 1
            while i < n and cleaned[i] != '"':
                if cleaned[i] == "\\" and i + 1 < n and cleaned[i + 1] in ('"', "\\", "$", "`", "\n"):
                    if cleaned[i + 1] != "\n":
                        buf.append(cleaned[i + 1])
                    i += 2
                else:
                    buf.append(cleaned[i])
                    i += 1
            if i >= n:
                return None
            i += 1
            continue
        if ch in (" ", "\t", "\r"):
            if in_word:
                tokens.append(("word", "".join(buf)))
                buf.clear()
                in_word = False
            i += 1
            continue
        if ch == "#" and not in_word:
            nl = cleaned.find("\n", i)
            if nl == -1:
                break
            i = nl
            continue
        if ch in ("\n", ";", "&", "|", "(", ")"):
            if in_word:
                tokens.append(("word", "".join(buf)))
                buf.clear()
                in_word = False
            if ch in ("&", "|") and i + 1 < n and cleaned[i + 1] == ch:
                tokens.append(("op", ch * 2))
                i += 2
            elif ch == "\n":
                tokens.append(("op", ";"))
                i += 1
            else:
                tokens.append(("op", ch))
                i += 1
            continue
        if ch in ("<", ">"):
            if in_word:
                w = "".join(buf)
                buf.clear()
                in_word = False
                if not w.isdigit():
                    tokens.append(("word", w))
            tokens.append(("redir", ch))
            if i + 1 < n and cleaned[i + 1] in ("<", ">", "&"):
                i += 2
            else:
                i += 1
            continue
        in_word = True
        buf.append(ch)
        i += 1
    if in_word:
        tokens.append(("word", "".join(buf)))

    segments = []
    cur = []
    prev_op = ""
    skip_next_word = False
    for kind, val in tokens:
        if kind == "redir":
            skip_next_word = True
            continue
        if kind == "word":
            if skip_next_word:
                skip_next_word = False
                continue
            cur.append(val)
            continue
        skip_next_word = False
        if cur:
            segments.append((cur, prev_op, val))
            cur = []
        prev_op = val
    if cur:
        segments.append((cur, prev_op, ""))

    if depth == 0:
        expanded = []
        for argv, p_op, n_op in segments:
            _, rest = _strip_leading_assigns_and_env(argv)
            if (
                len(rest) >= 3
                and os.path.basename(rest[0]) in ("sh", "bash", "zsh")
                and rest[1] in ("-c", "-lc")
            ):
                inner = _lex_shell_commands(rest[2], depth=1)
                if inner:
                    for idx, (i_argv, i_p, i_n) in enumerate(inner):
                        expanded.append((
                            i_argv,
                            p_op if idx == 0 else i_p,
                            n_op if idx == len(inner) - 1 else i_n,
                        ))
                    continue
            expanded.append((argv, p_op, n_op))
        return expanded
    return segments


def _update_vmap(args, vmap):
    if not isinstance(args, str) or "=" not in args:
        return
    segs = _lex_shell_commands(_unwrap_shell_script(args))
    if not segs:
        return
    home_s = str(H)
    for argv, _, _ in segs:
        assigns, rest = _strip_leading_assigns_and_env(argv)
        if rest or not assigns:
            continue
        for k, v in assigns:
            if k in _SKIP_ASSIGN_KEYS:
                continue
            for vk, vv in list(vmap.items()):
                v = v.replace(f"${{{vk}}}", vv).replace(f"${vk}", vv)
            v = v.replace("$HOME", home_s)
            if v == "~" or v.startswith("~/"):
                v = home_s + v[1:]
            vmap[k] = v


def _resolve_local_path(raw_p, cwd, vmap, allow_dir=False):
    if not isinstance(raw_p, str):
        return None
    raw_p = raw_p.strip("'\"`")
    if not raw_p or (not allow_dir and raw_p.startswith("-")):
        return None
    if vmap and "$" in raw_p:
        for vk, vv in vmap.items():
            raw_p = raw_p.replace(f"${{{vk}}}", vv).replace(f"${vk}", vv)
    raw_p = raw_p.replace("$HOME", str(H))
    if any(ch in raw_p for ch in "*?{}[]$"):
        return None
    raw_p = os.path.expanduser(raw_p)
    if not os.path.isabs(raw_p):
        if not cwd:
            return None
        raw_p = os.path.normpath(os.path.join(cwd, raw_p))
    try:
        st = os.stat(raw_p)
        if allow_dir:
            return raw_p if stat.S_ISDIR(st.st_mode) else None
        if stat.S_ISREG(st.st_mode) and 0 < st.st_size <= MAX_SAMPLE:
            return raw_p
    except OSError:
        return None
    return None


def _measure_output_fallback(d, out_text, t, client, sid, call_key):
    if not out_text:
        return False
    recorded = False
    for idx, qm in enumerate(_RE_QUIET_LOG.finditer(out_text)):
        qdir_str = qm.group(1)
        qdir = Path(qdir_str)
        try:
            if not qdir.is_dir():
                continue
            chunks = []
            total_sz = 0
            for qf in sorted(qdir.iterdir()):
                if qf.name == "events.jsonl":
                    continue
                st = qf.stat()
                if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_SAMPLE:
                    continue
                total_sz += st.st_size
                if total_sz > MAX_SAMPLE:
                    break
                chunks.append(qf.read_text(errors="ignore"))
            if not chunks or total_sz > MAX_SAMPLE:
                continue
            ft = count_tokens("".join(chunks))
            ot = count_tokens(out_text)
            if ft is None or ot is None:
                continue
            st_tok = ot
            if ft > st_tok:
                ref = key((sid, key(qdir_str)))
                if record_auto_pair(
                    d, t, "focus-read", "other", client, sid,
                    (call_key, "quiet", idx), ft, st_tok, ref=ref,
                ):
                    recorded = True
        except OSError:
            continue
    if recorded:
        return True
    seen_chunks = 0
    for idx, jm in enumerate(_RE_TRUNC_JSON.finditer(out_text)):
        orig = int(jm.group(1))
        try:
            body = json.loads('"' + jm.group(2) + '"')
        except Exception:
            body = jm.group(2)
        st_tok = count_tokens(body)
        if st_tok is not None and orig > st_tok:
            if record_auto_pair(
                d, t, "focus-read", "other", client, sid,
                (call_key, "trunc-json", idx), orig, st_tok,
            ):
                recorded = True
            seen_chunks += 1
    if not seen_chunks:
        for idx, wm in enumerate(_RE_TRUNC_WARN.finditer(out_text)):
            orig = int(wm.group(1))
            st_tok = count_tokens(out_text)
            if st_tok is not None and orig > st_tok:
                if record_auto_pair(
                    d, t, "focus-read", "other", client, sid,
                    (call_key, "trunc-warn", idx), orig, st_tok,
                ):
                    recorded = True
    return recorded


def _auto_digest_exists(d, client, sid, digest_seed):
    return (
        d.execute(
            "select 1 from attribution where digest=? limit 1",
            (key(("auto", client, sid, digest_seed)),),
        ).fetchone()
        is not None
    )


def _measure_unwrapped_prkit_argv(d, pr_args, cmd, out_text, t, client, sid, call_key, raw_sid=None):
    if not pr_args or not out_text:
        return False
    prkit_home = Path(os.environ.get("PRKIT_HOME", H / ".local/state/prkit"))
    subcmd = pr_args[0]
    if subcmd == "read":
        for line in out_text.splitlines():
            sline = line.strip()
            if len(sline) < 20 or not sline.startswith("{") or not sline.endswith("}"):
                continue
            try:
                obj = json.loads(sline)
            except Exception:
                continue
            if (
                isinstance(obj, dict)
                and isinstance(obj.get("handle"), str)
                and isinstance(obj.get("offset"), int)
                and not isinstance(obj.get("offset"), bool)
                and re.fullmatch(r"@[0-9a-f]{64}", obj["handle"])
            ):
                h = obj["handle"][1:]
                # Match bridge.py's raw-session-ID reference scheme so mixed
                # tm-prkit / plain prkit pagination shares one comparison chain.
                primary_ref = key((raw_sid, h))
                if obj["offset"] == 0:
                    body, _ = read_local_text(str(prkit_home / "pages" / h))
                    if body is None:
                        continue
                    unnum = re.sub(r"(?m)^\d+ ", "", body)
                    full_tok = count_tokens(unnum)
                    sent_tok = count_tokens(sline + "\n")
                    if full_tok is not None and sent_tok is not None:
                        p = phase(cmd + " " + body[:2048])
                        seed = (call_key, "prkit-read", h)
                        if record_auto_pair(
                            d, t, "read", p, client, sid,
                            seed, full_tok, sent_tok, ref=primary_ref,
                        ) or _auto_digest_exists(d, client, sid, seed):
                            return True
                elif obj["offset"] > 0:
                    row = None
                    matched_ref = primary_ref
                    for cand_ref in (primary_ref, key((None, h))):
                        row = d.execute(
                            "select phase from pairs where ref=? and op='read' order by rowid desc limit 1",
                            (cand_ref,),
                        ).fetchone()
                        if row:
                            matched_ref = cand_ref
                            break
                    if row:
                        sent_tok = count_tokens(sline + "\n")
                        if sent_tok is not None:
                            seed = (call_key, "prkit-page", h, obj["offset"])
                            if record_auto_pair(
                                d, t, "page", row[0], client, sid,
                                seed, 0, sent_tok, ref=matched_ref, dedup_ref=False,
                            ) or _auto_digest_exists(d, client, sid, seed):
                                return True
        return False
    if subcmd in ("show", "refresh", "delta", "watch", "turn"):
        if "prkit:" in out_text or _RE_NONZERO_EXIT.search(out_text):
            return False
        if any(a == "--section" or a.startswith("--section=") for a in pr_args[1:]):
            return False
        pos_args = [a for a in pr_args[1:] if not a.startswith("-")]
        if len(pos_args) < 2 or not pos_args[1].isdigit():
            return False
        repo, num_s = pos_args[0].lower(), pos_args[1]
        if not re.fullmatch(r"[a-z0-9_.-]+/[a-z0-9_.-]+(?:/[a-z0-9_.-]+)?", repo):
            return False
        has_prkit_json = False
        for line in out_text.splitlines():
            sline = line.strip()
            if len(sline) < 2 or not sline.startswith("{") or not sline.endswith("}"):
                continue
            try:
                obj = json.loads(sline)
            except (ValueError, TypeError):
                continue
            if isinstance(obj, dict) and (obj.keys() & _PRKIT_OK_KEYS):
                has_prkit_json = True
                break
        if not has_prkit_json:
            return False
        ledger = prkit_home / "ledger.db"
        if ledger.is_file():
            if repo.count("/") == 1:
                repo = "github.com/" + repo
            rec_key = f"{repo}/{int(num_s)}"
            try:
                with closing(
                    sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True, timeout=0.1)
                ) as ldb:
                    row = ldb.execute(
                        "select data from records where id=?", (rec_key,)
                    ).fetchone()
                if row:
                    rec = json.loads(row[0])
                    pr = rec.get("pr")
                    if isinstance(pr, dict):
                        compact = json.dumps(pr, ensure_ascii=False, separators=(",", ":")) + "\n"
                        full_tok = count_tokens(compact)
                        sent_tok = count_tokens(out_text)
                        if full_tok and sent_tok is not None:
                            p = {"delta": "review", "watch": "CI", "turn": "merge"}.get(subcmd, "PR")
                            seed = (call_key, "prkit-cmd", subcmd, rec_key)
                            if record_auto_pair(
                                d, t, subcmd, p, client, sid,
                                seed, full_tok, sent_tok,
                            ) or _auto_digest_exists(d, client, sid, seed):
                                return True
            except (sqlite3.Error, ValueError, TypeError, OSError):
                pass  # Unreadable or incompatible PR Kit ledger is optional.
    return False


def _parse_sed_slice(args):
    quiet = False
    script = None
    files = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            files.extend(args[i + 1:])
            break
        if a in ("--quiet", "--silent"):
            quiet = True
            i += 1
            continue
        if a in ("-i", "--in-place") or a.startswith("--in-place="):
            return None
        if a in ("-e", "--expression") and i + 1 < len(args):
            if script is None:
                script = args[i + 1]
            i += 2
            continue
        if a.startswith("-e") and len(a) > 2:
            if script is None:
                script = a[2:]
            i += 1
            continue
        if a.startswith("-") and len(a) > 1 and not a.startswith("--"):
            flags = a[1:]
            if "i" in flags:
                return None
            if "n" in flags:
                quiet = True
            i += 1
            continue
        if a.startswith("--"):
            i += 1
            continue
        if script is None:
            script = a
        else:
            files.append(a)
        i += 1
    if not quiet or not script or not files:
        return None
    m = _RE_SED_PRINT.match(script)
    if not m:
        return None
    return int(m.group(1)), m.group(2), files


def _parse_head_tail(args):
    n_ln = 10
    files = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            files.extend(args[i + 1:])
            break
        if a in ("-c", "--bytes") or a.startswith("--bytes=") or (a.startswith("-c") and len(a) > 2):
            return None
        if a in ("-n", "--lines") and i + 1 < len(args):
            val = args[i + 1].lstrip("+")
            if not val.isdigit():
                return None
            n_ln = int(val)
            i += 2
            continue
        if a.startswith("--lines="):
            val = a.split("=", 1)[1].lstrip("+")
            if not val.isdigit():
                return None
            n_ln = int(val)
            i += 1
            continue
        if a.startswith("-n") and len(a) > 2:
            val = a[2:].lstrip("+")
            if not val.isdigit():
                return None
            n_ln = int(val)
            i += 1
            continue
        m = _RE_SHORT_NUM.match(a)
        if m:
            n_ln = int(m.group(1))
            i += 1
            continue
        if a.startswith("-") and len(a) > 1:
            i += 1
            continue
        files.append(a)
        i += 1
    if not files or n_ln <= 0:
        return None
    return n_ln, files


def _parse_search_files(args):
    has_explicit_pat = False
    positional = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            positional.extend(args[i + 1:])
            break
        if a in _SEARCH_VAL_FLAGS and i + 1 < len(args):
            if a in ("-e", "-f", "--regexp", "--file"):
                has_explicit_pat = True
            i += 2
            continue
        if a.startswith("--") and "=" in a:
            flag = a.split("=", 1)[0]
            if flag in ("--regexp", "--file"):
                has_explicit_pat = True
            i += 1
            continue
        if a.startswith("-e") and len(a) > 2:
            has_explicit_pat = True
            i += 1
            continue
        if a.startswith("-f") and len(a) > 2:
            has_explicit_pat = True
            i += 1
            continue
        if a.startswith("-") and len(a) > 1:
            i += 1
            continue
        positional.append(a)
        i += 1
    return positional if has_explicit_pat else positional[1:]


def measure_shell(d, cmd, out_text, t, client, sid, call_key, cwd=None, vmap=None, raw_sid=None):
    if encoder() is None:
        return False
    if isinstance(out_text, str) and _RE_RUNNING_SHELL.search(out_text):
        return False
    recorded = False
    if isinstance(cmd, str) and cmd and not (isinstance(out_text, str) and _RE_NONZERO_EXIT.search(out_text)):
        segments = _lex_shell_commands(_unwrap_shell_script(cmd))
        if segments:
            cur_cwd = cwd
            local_vmap = dict(vmap or {})
            is_loop = False
            full_cats = set()
            exec_cmds = []
            home_s = str(H)
            for argv, p_op, n_op in segments:
                assigns, rest = _strip_leading_assigns_and_env(argv)
                if not rest:
                    for k, v in assigns:
                        if k in _SKIP_ASSIGN_KEYS:
                            continue
                        for vk, vv in list(local_vmap.items()):
                            v = v.replace(f"${{{vk}}}", vv).replace(f"${vk}", vv)
                        v = v.replace("$HOME", home_s)
                        if v == "~" or v.startswith("~/"):
                            v = home_s + v[1:]
                        local_vmap[k] = v
                    continue
                seg_vmap = dict(local_vmap)
                for k, v in assigns:
                    for vk, vv in list(seg_vmap.items()):
                        v = v.replace(f"${{{vk}}}", vv).replace(f"${vk}", vv)
                    v = v.replace("$HOME", home_s)
                    if v == "~" or v.startswith("~/"):
                        v = home_s + v[1:]
                    seg_vmap[k] = v
                while rest and rest[0] in _SHELL_PREFIX_KW:
                    if rest[0] == "do":
                        is_loop = True
                    rest = rest[1:]
                if not rest:
                    continue
                prog = os.path.basename(rest[0])
                args = rest[1:]
                if prog in ("for", "while", "until"):
                    is_loop = True
                    continue
                if prog in ("done", "fi", "esac", "then", "else", "elif", "case"):
                    continue
                if prog == "ssh":
                    continue
                if prog == "cd" and p_op != "|" and n_op != "|":
                    target_dir = args[0] if args else home_s
                    resolved_dir = _resolve_local_path(target_dir, cur_cwd, seg_vmap, allow_dir=True)
                    cur_cwd = resolved_dir
                    continue
                if prog == "cat" and n_op != "|":
                    for a in args:
                        if not a.startswith("-"):
                            rp = _resolve_local_path(a, cur_cwd, seg_vmap)
                            if rp:
                                full_cats.add(rp)
                    exec_cmds.append((prog, args, p_op, cur_cwd, seg_vmap))
                    continue
                if p_op != "|":
                    pr_args = None
                    if prog in ("prkit", "prkit_cli.py", "prkit-cli"):
                        pr_args = args
                    elif prog.startswith("python") and len(args) >= 2 and args[0] == "-m" and args[1] == "prkit":
                        pr_args = args[2:]
                    elif prog.startswith("python") and args and os.path.basename(args[0]) in ("prkit", "prkit_cli.py", "prkit-cli"):
                        pr_args = args[1:]
                    if pr_args is not None:
                        if _measure_unwrapped_prkit_argv(d, pr_args, cmd, out_text, t, client, sid, call_key, raw_sid=raw_sid):
                            recorded = True
                        exec_cmds.append((prog, args, p_op, cur_cwd, seg_vmap))
                        continue
                exec_cmds.append((prog, args, p_op, cur_cwd, seg_vmap))

            is_single_cmd = len(exec_cmds) == 1
            out_tok_full = count_tokens(out_text) if (is_single_cmd and out_text) else None
            file_cache = {}

            def cached_read(fp):
                if fp not in file_cache:
                    file_cache[fp] = read_local_text(fp)
                return file_cache[fp]

            def rec_or_exists(op, seed, ft, st_tok, ref, dedup_ref=True):
                if record_auto_pair(d, t, op, "other", client, sid, seed, ft, st_tok, ref=ref, dedup_ref=dedup_ref):
                    return True
                return _auto_digest_exists(d, client, sid, seed)

            for idx, (prog, args, p_op, c_cwd, c_vmap) in enumerate(exec_cmds):
                if p_op == "|":
                    continue
                if not is_loop and prog == "sed":
                    parsed = _parse_sed_slice(args)
                    if not parsed:
                        continue
                    a_raw, b_raw, file_args = parsed
                    for fidx, raw_fp in enumerate(file_args):
                        fp = _resolve_local_path(raw_fp, c_cwd, c_vmap)
                        if not fp or fp in full_cats:
                            continue
                        txt, ft = cached_read(fp)
                        if txt is None or not ft:
                            continue
                        lines = txt.splitlines(True)
                        a_ln = max(1, a_raw)
                        b_ln = len(lines) if b_raw == "$" else min(len(lines), int(b_raw))
                        if a_ln == 1 and b_ln >= len(lines):
                            continue
                        sub_tok = count_tokens("".join(lines[a_ln - 1:b_ln]))
                        if sub_tok is None:
                            continue
                        sent_tok = max(sub_tok, out_tok_full) if out_tok_full is not None else sub_tok
                        if sent_tok < ft:
                            ref = key((sid, key(txt)))
                            if rec_or_exists("focus-read", (call_key, "sed", idx, fidx), ft, sent_tok, ref):
                                recorded = True
                elif not is_loop and prog in ("head", "tail"):
                    parsed = _parse_head_tail(args)
                    if not parsed:
                        continue
                    n_ln, file_args = parsed
                    for fidx, raw_fp in enumerate(file_args):
                        fp = _resolve_local_path(raw_fp, c_cwd, c_vmap)
                        if not fp or fp in full_cats:
                            continue
                        txt, ft = cached_read(fp)
                        if txt is None or not ft:
                            continue
                        lines = txt.splitlines(True)
                        if n_ln >= len(lines):
                            continue
                        sub = "".join(lines[:n_ln] if prog == "head" else lines[-n_ln:])
                        sub_tok = count_tokens(sub)
                        if sub_tok is None:
                            continue
                        sent_tok = max(sub_tok, out_tok_full) if out_tok_full is not None else sub_tok
                        if sent_tok < ft:
                            ref = key((sid, key(txt)))
                            if rec_or_exists("focus-read", (call_key, prog, idx, fidx), ft, sent_tok, ref):
                                recorded = True
                elif prog in ("rg", "grep"):
                    cand_args = _parse_search_files(args)
                    cand_files = []
                    for w in cand_args:
                        fp = _resolve_local_path(w, c_cwd, c_vmap)
                        if fp and fp not in full_cats and fp not in cand_files:
                            cand_files.append(fp)
                    if not cand_files:
                        continue
                    sent_tok = count_tokens(out_text)
                    if sent_tok is None:
                        continue
                    temp_bases = []
                    for fp in cand_files:
                        txt, ft = cached_read(fp)
                        if txt is not None and ft:
                            temp_bases.append((txt, ft))
                    if temp_bases and sum(x[1] for x in temp_bases) > sent_tok:
                        seen_refs = set()
                        wrote_any = False
                        for fidx, (txt, ft) in enumerate(temp_bases):
                            r = key((sid, key(txt)))
                            if r in seen_refs:
                                continue
                            seen_refs.add(r)
                            s_part = sent_tok if not wrote_any else 0
                            if rec_or_exists("focus-search", (call_key, "rg", idx, fidx), ft, s_part, r):
                                wrote_any = True
                        if wrote_any:
                            recorded = True
                            break

    if not recorded:
        recorded = _measure_output_fallback(d, out_text, t, client, sid, call_key)
    return recorded


def connect():
    d = sqlite3.connect(B / "counts.db", timeout=2)
    d.executescript("""pragma journal_mode=WAL;
 create table if not exists loss(id blob primary key,changed integer,idle integer);
 create table if not exists usage(id blob primary key,t integer,client text,phase text,i integer,c integer,o integer);
 create index if not exists times on usage(t);
 create table if not exists state(id blob primary key,data text);
 create table if not exists pairs(t integer,op text,phase text,ref blob,full integer,sent integer,paged integer,n integer);
 create table if not exists cumulative(id integer primary key,tokens integer);
 insert or ignore into cumulative select 1,coalesce(sum(i+o),0) from usage where not exists(select 1 from cumulative);
 create trigger if not exists tally after insert on usage begin update cumulative set tokens=tokens+new.i+new.o; end;
 create trigger if not exists adjust after update on usage begin update cumulative set tokens=tokens+new.i+new.o-old.i-old.o; end;
 create table if not exists models(id blob primary key,model text);
 create table if not exists contexts(sid blob,t integer,model text,primary key(sid,t));
 create table if not exists attribution(pair integer primary key,client text,sid blob,digest blob);
 create index if not exists pairtime on pairs(t);
 create index if not exists hashes on attribution(digest);
 create table if not exists heartbeat(last integer);
 create index if not exists handles on pairs(ref,t);
 """)
    return d


def get(d, k):
    r = d.execute("select data from state where id=?", (key(k),)).fetchone()
    return json.loads(r[0]) if r else {}


def put(d, k, v):
    d.execute("insert or replace into state values(?,?)", (key(k), json.dumps(v)))


patterns = [
    (p, re.compile(r, re.I))
    for p, r in [
        (
            "merge",
            r"\bgh pr merge\b|merge_pull_request|/merge\b|\bgit (merge|rebase|pull)\b|prkit (turn|release)\b",
        ),
        (
            "review",
            r"@codex\b|codex-connector|reviewthreads|pull_request_review|reviewcomments|/reviews\b|request[_ -]review|prkit delta|codex review",
        ),
        (
            "CI",
            r"\bgh (run|pr checks|workflow)\b|check[-_]runs|statuscheckrollup|prkit watch|actions/runs",
        ),
        ("PR", r"\bgh pr\b|pull_request|prkit (show|refresh|reserve)|/pulls/"),
    ]
]


def phase(s):
    if "<<" in s:
        s = s.split("<<", 1)[0]

    return next((p for p, r in patterns if r.search(s[:24000])), "other")


def model_name(value):
    return (
        value
        if isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9._:/+-]{1,100}", value)
        and value != "<synthetic>"
        else None
    )


def context(d, sid, t, model):
    if model_name(model):
        d.execute("insert or replace into contexts values(?,?,?)", (sid, t, model))


def identify(d, result, t, a, sid, end_t=None):
    if isinstance(result, list):
        matched = False
        for item in result:
            if isinstance(item, dict):
                if identify(d, item.get("text"), t, a, sid, end_t=end_t):
                    matched = True
        return matched
    if not isinstance(result, str) or len(result) > 100000:
        return False
    upper = max(t, end_t if end_t is not None else t) + 5
    matched = False
    for line in result.splitlines():
        line = line.strip()
        if len(line) < 15 or not line.startswith("{") or not line.endswith("}"):
            continue
        dig = key(line)
        matches = d.execute(
            """select pair from attribution join pairs on pairs.rowid=pair
                 where digest=? and pairs.t between ? and ? and (client is null or client=?) and sid is null limit 2""",
            (dig, t - 180, upper, a),
        ).fetchall()
        if len(matches) == 1:
            d.execute(
                "update attribution set client=?, sid=? where pair=?",
                (a, sid, matches[0][0]),
            )
            matched = True
        elif d.execute(
            """select 1 from attribution join pairs on pairs.rowid=pair
                 where digest=? and pairs.t between ? and ? limit 1""",
            (dig, t - 180, upper),
        ).fetchone():
            matched = True
    return matched


def event(d, id, t, a, p, i, c, o, model=None, state=None):
    if not (0 <= c <= i and o >= 0 and i + o):
        return
    if state is not None:
        ident = key((a, id))
        prev = state.get("last_request")
        current = [ident.hex(), t, model_name(model), c]
        if prev and prev[0] != current[0] and prev[3] and c == 0 and i >= 20000 and t >= prev[1]:
            changed = int(bool(prev[2] and current[2] and prev[2] != current[2]))
            idle = int(a != "Antigravity" and t-prev[1] >= 900)
            d.execute("insert or ignore into loss values(?,?,?)",(ident,changed,idle))
        if c and prev and prev[0] == current[0] and not prev[3]:
            d.execute("delete from loss where id=?", (ident,))
        state["last_request"] = current
    if model_name(model):
        d.execute("insert or replace into models values(?,?)", (key((a, id)), model))
    d.execute(
        """insert into usage values(?,?,?,?,?,?,?) on conflict(id) do update set
 i=max(i,excluded.i),o=max(o,excluded.o),c=max(c,excluded.c),
 phase=case when phase='other' then excluded.phase else phase end""",
        (key((a, id)), t, a, p, i, c, o),
    )


def logs(d, path, a, s, start, emit_usage=True):
    raw_sid = path.stem[-36:]
    sid = key((a, raw_sid))
    cwd = None
    vmap = {}
    calls = {}
    with path.open("rb") as f:
        size = os.fstat(f.fileno()).st_size
        pos = s.get("pos", 0)
        if pos > size:
            s.clear()
            pos = 0
        if pos > 0:
            # Bounded O(1) context recovery: read at most one checkpointed cwd line
            # (stored only as a byte offset) and the trailing 256 KiB before pos.
            cwd_off = s.get("cwd_off")
            if type(cwd_off) is int and 0 <= cwd_off < pos:
                f.seek(cwd_off)
                cline = f.readline(65536)
                if cline and cline.endswith(b"\n"):
                    try:
                        crow = json.loads(cline)
                        cval = (crow.get("payload") or {}).get("cwd") if a == "Codex" else crow.get("cwd")
                        if isinstance(cval, str):
                            cwd = cval
                    except (ValueError, KeyError, TypeError, AttributeError):
                        pass  # Optional cwd hint; fall back to trailing window.
            call_window = max(0, pos - 262144)
            f.seek(call_window)
            if call_window > 0:
                f.readline()  # Discard partial leading line.
            while f.tell() < pos:
                pline = f.readline()
                if not pline or not pline.endswith(b"\n"):
                    break
                need_cwd = b'"cwd"' in pline
                need_call = (
                    (a == "Codex" and (b'function_call"' in pline or b'tool_call"' in pline))
                    or (a == "Claude" and b'"tool_use"' in pline)
                )
                if not (need_cwd or need_call):
                    continue
                try:
                    prow = json.loads(pline)
                    px = prow.get("payload") or {}
                    if a == "Codex":
                        if prow.get("type") in ("turn_context", "session_meta") and isinstance(px.get("cwd"), str):
                            cwd = px["cwd"]
                        elif px.get("type") in ("function_call", "custom_tool_call"):
                            pargs, pcwd = _extract_codex_cmd(px.get("arguments", px.get("input", "")), cwd)
                            _update_vmap(pargs, vmap)
                            cid = px.get("call_id")
                            if need_call and cid:
                                pt = int(datetime.datetime.fromisoformat(prow["timestamp"]).timestamp())
                                calls[cid] = (pt, str(px.get("name", "")), pargs, dict(vmap), pcwd)
                    else:
                        if isinstance(prow.get("cwd"), str):
                            cwd = prow["cwd"]
                        if need_call and prow.get("type") == "assistant":
                            pt = int(datetime.datetime.fromisoformat(prow["timestamp"]).timestamp())
                            for v in prow.get("message", {}).get("content", []):
                                if isinstance(v, dict) and v.get("type") == "tool_use" and v.get("id"):
                                    calls[v["id"]] = (pt, str(v.get("name", "")), v.get("input") or {}, cwd)
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
            f.seek(pos)
        while True:
            line_off = f.tell()
            line = f.readline()
            if not line or not line.endswith(b"\n"):
                break
            s["pos"] = f.tell()
            if a == "Codex" and not (
                b"token_count" in line
                or b"token_usage_record" in line
                or b'"turn_context"' in line
                or b'"session_meta"' in line
                or b'tool_call_output"' in line
                or b'"function_call_output"' in line
                or b'tool_call"' in line
                or b'function_call"' in line
            ):
                continue
            if (
                a == "Claude"
                and b'"usage"' not in line
                and b'"tool_result"' not in line
                and b'"tool_use"' not in line
                and b'"cwd"' not in line
            ):
                continue
            try:
                row = json.loads(line)
                ts = row["timestamp"]
                t = int(datetime.datetime.fromisoformat(ts).timestamp())
                if a == "Codex":
                    x = row.get("payload") or {}
                    if row.get("type") in ("turn_context", "session_meta"):
                        if isinstance(x.get("cwd"), str):
                            cwd = x["cwd"]
                            s["cwd_off"] = line_off
                        if row.get("type") == "turn_context" and emit_usage:
                            s["model"] = model_name(x.get("model"))
                            context(d, sid, t, s["model"])
                        continue
                    if x.get("type") in ("function_call_output", "custom_tool_call_output"):
                        if t >= start:
                            matched = identify(d, x.get("output"), t, a, sid)
                            if not matched and encoder() is not None:
                                cid = x.get("call_id")
                                out_text = _flatten_output(x.get("output"))
                                call_info = calls.pop(cid, None) if cid else None
                                if call_info is not None:
                                    ct, cname, cargs, cvmap, ccwd = call_info
                                    if cname in _EXEC_TOOLS:
                                        measure_shell(
                                            d, cargs, out_text, ct if ct >= start else t,
                                            a, sid, cid or (ts, t), cwd=ccwd, vmap=cvmap,
                                            raw_sid=raw_sid,
                                        )
                                else:
                                    _measure_output_fallback(
                                        d, out_text, t, a, sid, cid or (ts, t),
                                    )
                        continue
                    if x.get("type") in ("function_call", "custom_tool_call"):
                        cargs, pcwd = _extract_codex_cmd(x.get("arguments", x.get("input", "")), cwd)
                        _update_vmap(cargs, vmap)
                        cid = x.get("call_id")
                        if cid:
                            calls[cid] = (t, str(x.get("name", "")), cargs, dict(vmap), pcwd)
                        if emit_usage:
                            p = phase(str(x.get("name")) + " " + cargs)
                            if p != "other":
                                s["phase"] = [p, t]
                        continue
                    if not emit_usage:
                        continue
                    # Track cumulative streams separately because compaction can
                    # advance thread_token_usage without advancing total_token_usage.
                    if row.get("type") == "token_usage_record":
                        kind = "tur"
                        u = x.get("thread_token_usage")
                        last = x.get("usage")
                    elif x.get("type") == "token_count":
                        kind = "tc"
                        info = x.get("info") or {}
                        u = info.get("total_token_usage")
                        last = info.get("last_token_usage")
                    else:
                        continue
                    if not u:
                        continue
                    names = ["input_tokens", "cached_input_tokens", "output_tokens"]
                    cur = [u.get(k, 0) for k in names]
                    if any(type(v) is not int or v < 0 for v in cur) or cur[1] > cur[0]:
                        continue
                    prev_key = f"prev_{kind}"
                    if kind == "tc" and prev_key not in s and "prev" in s:
                        s[prev_key] = s.pop("prev")
                    prev = s.get(prev_key)
                    s[prev_key] = cur
                    if prev == cur:
                        continue
                    other_kind = "tc" if kind == "tur" else "tur"
                    since_self_key = f"since_{kind}"
                    since_other_key = f"since_{other_kind}"
                    is_reset = prev is None or any(xv < yv for xv, yv in zip(cur, prev))
                    if is_reset:
                        cand = [(last or u).get(k, 0) for k in names]
                        if any(type(v) is not int or v < 0 for v in cand) or cand[1] > cand[0]:
                            continue
                        delta = cand
                    else:
                        delta = [xv - yv for xv, yv in zip(cur, prev)]
                        since_self = s.get(since_self_key) or [0, 0, 0]
                        if any(sv > 0 for sv in since_self):
                            # Subtract only usage already recorded via the other stream
                            # since this stream last advanced.
                            ov = [min(dv, sv) for dv, sv in zip(delta, since_self)]
                            rem = [dv - ov_i for dv, ov_i in zip(delta, ov)]
                            if rem[1] <= rem[0]:
                                delta = rem
                                s[since_self_key] = [sv - ov_i for sv, ov_i in zip(since_self, ov)]
                    if not any(delta):
                        s.pop("pair_turn", None)
                        continue
                    pair = s.get("pair_turn")
                    if is_reset and pair and pair[0] != kind and pair[2] == delta and abs(t - pair[1]) <= 5:
                        s.pop("pair_turn", None)
                        s[since_self_key] = [0, 0, 0]
                        continue
                    if is_reset:
                        s[since_self_key] = [0, 0, 0]
                    since_other = s.get(since_other_key) or [0, 0, 0]
                    s[since_other_key] = [sv + dv for sv, dv in zip(since_other, delta)]
                    s["pair_turn"] = [kind, t, delta]
                    p, pt = s.pop("phase", ["other", 0])
                    if t >= start:
                        event(
                            d,
                            (kind, ts, cur),
                            t,
                            a,
                            p if abs(t - pt) < 180 else "other",
                            *delta,
                            model=s.get("model"), state=s,
                        )
                else:
                    if isinstance(row.get("cwd"), str):
                        cwd = row["cwd"]
                        s["cwd_off"] = line_off
                    if row.get("type") == "assistant":
                        x = row["message"]
                        for v in x.get("content", []):
                            if isinstance(v, dict) and v.get("type") == "tool_use" and v.get("id"):
                                if t >= start - 300:
                                    calls[v["id"]] = (t, str(v.get("name", "")), v.get("input") or {}, cwd)
                        if not emit_usage or t < start:
                            continue
                        u = x.get("usage") or {}
                        if not x.get("id") or x["id"] == "<synthetic>":
                            continue
                        p = phase(
                            str(
                                [
                                    v
                                    for v in x.get("content", [])
                                    if isinstance(v, dict) and v.get("type") == "tool_use"
                                ]
                            )
                        )
                        context(d, sid, t, x.get("model"))
                        c = u.get("cache_read_input_tokens", 0)
                        event(
                            d,
                            x["id"],
                            t,
                            a,
                            p,
                            u.get("input_tokens", 0)
                            + c
                            + u.get("cache_creation_input_tokens", 0),
                            c,
                            u.get("output_tokens", 0),
                            model=x.get("model"), state=s,
                        )
                    elif t >= start and row.get("type") == "user":
                        for v in row.get("message", {}).get("content", []):
                            if isinstance(v, dict) and v.get("type") == "tool_result":
                                matched = identify(d, v.get("content"), t, a, sid)
                                if not matched and encoder() is not None:
                                    tid = v.get("tool_use_id")
                                    call_info = calls.pop(tid, None) if tid else None
                                    if call_info is not None:
                                        ct, tname, inp, ccwd = call_info
                                        out_text = _flatten_output(v.get("content"))
                                        ev_t = ct if ct >= start else t
                                        if not isinstance(inp, dict):
                                            continue
                                        if tname == "Read" and ("offset" in inp or "limit" in inp):
                                            fp = _resolve_local_path(inp.get("file_path"), ccwd, None)
                                            if fp:
                                                txt, ft = read_local_text(fp)
                                                st_tok = count_tokens(out_text)
                                                if txt is not None and ft and st_tok is not None and st_tok < ft:
                                                    ref = key((sid, key(txt)))
                                                    record_auto_pair(
                                                        d, ev_t, "focus-read", "other", a, sid,
                                                        (tid, "Read"), ft, st_tok, ref=ref,
                                                    )
                                        elif tname == "Grep" and inp.get("path"):
                                            fp = _resolve_local_path(inp.get("path"), ccwd, None)
                                            if fp:
                                                txt, ft = read_local_text(fp)
                                                st_tok = count_tokens(out_text)
                                                if txt is not None and ft and st_tok is not None and st_tok < ft:
                                                    ref = key((sid, key(txt)))
                                                    record_auto_pair(
                                                        d, ev_t, "focus-search", "other", a, sid,
                                                        (tid, "Grep"), ft, st_tok, ref=ref,
                                                    )
                                        elif tname == "Bash":
                                            measure_shell(
                                                d, str(inp.get("command", "")), out_text,
                                                ev_t, a, sid, tid, cwd=ccwd, raw_sid=raw_sid,
                                            )
            except (ValueError, KeyError, TypeError, AttributeError):
                s["bad"] = s.get("bad", 0) + 1


def ag(d, path, s, start, now, emit_usage=True):
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)
    ) as db:
        if emit_usage and "idx" not in s:
            st = path.stat()
            if getattr(st, "st_birthtime", st.st_mtime) < start:
                s["idx"] = db.execute(
                    "select coalesce(max(idx),-1) from gen_metadata"
                ).fetchone()[0]
        sid = key(("Antigravity", path.stem))
        start_step = -1 if not emit_usage else s.get("step_idx", -1)
        pending_in = (
            []
            if not emit_usage
            else [
                i
                for i in s.get("pending_steps", [])
                if type(i) is int and i >= 0
            ]
        )
        new_pending = []
        try:
            if pending_in:
                marks = ",".join("?" for _ in pending_in)
                step_sql = f"select idx, step_payload from steps where step_type = 132 and (idx > ? or idx in ({marks})) order by idx"
                step_params = (start_step, *pending_in)
            else:
                step_sql = "select idx, step_payload from steps where step_type = 132 and idx > ? order by idx"
                step_params = (start_step,)
            for idx, b in db.execute(step_sql, step_params):
                try:
                    top = dict(fields(b))
                    f5 = dict(fields(top[5]))
                    st_ts = now
                    if 1 in f5:
                        ts_msg = dict(fields(f5[1]))
                        if isinstance(ts_msg.get(1), int):
                            st_ts = ts_msg[1]
                    end_ts = st_ts
                    for tk in (8, 7, 6):
                        if tk in f5:
                            try:
                                cmsg = dict(fields(f5[tk]))
                                if isinstance(cmsg.get(1), int) and cmsg[1] >= end_ts:
                                    end_ts = cmsg[1]
                                    break
                            except (ValueError, IndexError, TypeError, AttributeError):
                                continue
                    if end_ts == st_ts:
                        end_ts = max(st_ts, now)
                    tname = ""
                    targs = {}
                    if 4 in f5:
                        fc = dict(fields(f5[4]))
                        raw_name = fc.get(2, b"")
                        tname = raw_name.decode(errors="ignore") if isinstance(raw_name, (bytes, bytearray)) else ""
                        raw_args = fc.get(3, b"")
                        if isinstance(raw_args, (bytes, bytearray)) and raw_args:
                            try:
                                parsed_args = json.loads(raw_args.decode(errors="ignore"))
                                if isinstance(parsed_args, dict):
                                    targs = parsed_args
                            except (ValueError, TypeError):
                                targs = {}
                    f140_2 = {}
                    info = {}
                    if 140 in top:
                        f140 = dict(fields(top[140]))
                        if 2 in f140:
                            f140_2 = dict(fields(f140[2]))
                            if 3 in f140_2:
                                info = dict(fields(f140_2[3]))
                    if info.get(5) == b"Running" and 1 not in f140_2:
                        if len(new_pending) < 64:
                            new_pending.append(idx)
                        s["step_idx"] = max(s.get("step_idx", -1), idx)
                        continue
                    s["step_idx"] = max(s.get("step_idx", -1), idx)
                    if st_ts < start:
                        continue
                    emitted = (
                        f140_2[1].decode(errors="ignore")
                        if isinstance(f140_2.get(1), (bytes, bytearray))
                        else ""
                    )
                    full_term = ""
                    if info.get(6) == b"terminal" and 10 in info:
                        t10 = dict(fields(dict(fields(info[10]))[3]))
                        if isinstance(t10.get(4), (bytes, bytearray)):
                            full_term = t10[4].decode(errors="ignore")
                    matched = identify(d, full_term or emitted, st_ts, "Antigravity", sid, end_t=end_ts)
                    if not matched and encoder() is not None:
                        if tname == "read_file":
                            if any(k in targs for k in ("StartLine", "EndLine", "ByteOffset")):
                                fp = targs.get("Path", "")
                                txt, ft = read_local_text(fp)
                                st_tok = count_tokens(emitted)
                                if txt is not None and ft and st_tok is not None and st_tok < ft:
                                    ref = key((sid, key(txt)))
                                    record_auto_pair(
                                        d, st_ts, "focus-read", "other", "Antigravity", sid,
                                        (f"step-{idx}", "read_file"), ft, st_tok, ref=ref,
                                    )
                        elif tname == "grep_search":
                            sp = targs.get("SearchPath", "")
                            txt, ft = read_local_text(sp)
                            st_tok = count_tokens(emitted)
                            if txt is not None and ft and st_tok is not None and st_tok < ft:
                                ref = key((sid, key(txt)))
                                record_auto_pair(
                                    d, st_ts, "focus-search", "other", "Antigravity", sid,
                                    (f"step-{idx}", "grep_search"), ft, st_tok, ref=ref,
                                )
                        elif tname == "run_command":
                            did = measure_shell(
                                d, str(targs.get("CommandLine", "")),
                                emitted or full_term, st_ts, "Antigravity", sid,
                                f"step-{idx}", cwd=targs.get("Cwd"), raw_sid=None,
                            )
                            if (
                                not did
                                and emitted.startswith("The tool's output was truncated")
                                and full_term
                                and len(full_term) > len(emitted)
                            ):
                                ft = count_tokens(full_term)
                                st_tok = count_tokens(emitted)
                                if ft and st_tok is not None and ft > st_tok:
                                    record_auto_pair(
                                        d, st_ts, "focus-read", "other", "Antigravity", sid,
                                        (f"step-{idx}", "ag-trunc"), ft, st_tok,
                                    )
                except (
                    KeyError,
                    IndexError,
                    ValueError,
                    AttributeError,
                    TypeError,
                ):
                    s["step_idx"] = max(s.get("step_idx", -1), idx)
                    continue
            if new_pending:
                s["pending_steps"] = new_pending
            else:
                s.pop("pending_steps", None)
        except sqlite3.OperationalError:
            pass  # Tool attribution is optional when the steps table is unavailable.
        if not emit_usage:
            return
        for idx, b in db.execute(
            "select idx,data from gen_metadata where idx>? order by idx",
            (s.get("idx", -1),),
        ):
            s["idx"] = idx
            try:
                meta = dict(fields(dict(fields(b))[1]))
                u = dict(fields(meta[4]))
                raw_m = meta.get(19)
                model = (
                    model_name(raw_m.decode(errors="ignore"))
                    if isinstance(raw_m, (bytes, bytearray))
                    else None
                )
                if not model and isinstance(u.get(1), int):
                    model = f"Model-{u[1]}"
                context(d, sid, now, model)
                c = u.get(5, 0)
                ident = u.get(12) or u.get(11) or u.get(7) or (path.stem, idx)
                event(
                    d,
                    ident,
                    now,
                    "Antigravity",
                    phase(meta.get(9, b"")[:24000].decode(errors="ignore")),
                    u.get(2, 0) + u.get(4, 0) + c,
                    c,
                    u.get(3, 0),
                    model=model, state=s,
                )
            except (ValueError, IndexError, TypeError, KeyError, AttributeError):
                s["bad"] = s.get("bad", 0) + 1


def files():
    for a, roots in [
        ("Codex", [H / ".codex/sessions"]),
        ("Claude", [H / ".claude/projects", H / ".claude-metered/projects"]),
        ("Antigravity", list(H.glob(".gemini/antigravity*/conversations"))),
    ]:
        for root in roots:
            for parent, dirs, names in os.walk(root):
                dirs[:] = [p for p in dirs if p not in ("tool-results", ".git")]
                suffix = ".db" if a == "Antigravity" else ".jsonl"
                for name in names:
                    if name.endswith(suffix):
                        path = Path(parent) / name
                        if not path.is_symlink():
                            yield a, path


def scan(d, now):
    m = get(d, "settings") or dict(
        start=now,
        until=now - 900,
        last=now - 900,
    )
    errors = 0
    retry = []
    for a, path in files():
        try:
            st = path.stat()
            mt = st.st_mtime_ns
            if a == "Antigravity":
                try:
                    mt = max(mt, os.stat(str(path) + "-wal").st_mtime_ns)
                except FileNotFoundError:
                    pass  # A database may have no active WAL.
            if (
                mt < (m["last"] - 3) * 10**9
                and not (a == "Antigravity" and "seed" not in m)
                and (not m.get("retry") or key(path).hex() not in m["retry"])
            ):
                continue
            k = (a, st.st_dev, st.st_ino, path.name)
            s = get(d, k)
            if s.get("mt") == mt:
                continue
            with d:
                if a == "Antigravity":
                    ag(d, path, s, m["start"], now)
                else:
                    logs(d, path, a, s, m["until"])
                s["mt"] = mt
                put(d, k, s)
        except FileNotFoundError:
            pass  # A session file can disappear during rotation.
        except (sqlite3.Error, OSError):
            errors += 1
            retry.append(key(path).hex())
    m.update(last=now, seed=True, errors=errors, retry=retry)
    with d:
        put(d, "settings", m)
        d.execute(
            "insert or replace into heartbeat(rowid,last) values(1,?)", (m["last"],)
        )
    return m


def totals(d, since):
    return d.execute(
        "select total(i),total(c),total(o) from usage where t>=?", (since,)
    ).fetchone()


def summary(d, now, mins):
    since = now - mins * 60 if mins else 0
    i, c, o = map(int, totals(d, since))
    return f"{str(mins) + 'm' if mins else 'Tracked'} · {i + o:,} tokens · {i:,} in ({c:,} cached) · {o:,} out"


def report(d, now, mins):
    m = get(d, "settings")
    print(summary(d, now, mins))
    since = now - mins * 60 if mins else 0
    for col in ("client", "phase"):
        rows = {
            p: (i, c, o)
            for p, i, c, o in d.execute(
                f"select {col},sum(i),sum(c),sum(o) from usage where t>=? group by 1",
                (since,),
            )
        }
        for p in (
            ["Codex", "Claude", "Antigravity"]
            if col == "client"
            else ["review", "CI", "merge", "PR"]
        ):
            i, c, o = rows.get(p, (0, 0, 0))
            if col == "client" or i + o:
                print(f"  {p:13} {i:,} in · {c:,} cached · {o:,} out")
    print("Tool comparisons · full → emitted · signed reduction (o200k)")
    rows = d.execute(
        "select phase,op,sum(n),sum(full),sum(sent) from pairs where t>=? group by 1,2",
        (since,),
    ).fetchall()
    if not rows:
        print("  No samples in this window.")
    else:
        full = sum(row[3] for row in rows)
        sent = sum(row[4] for row in rows)
        print(f"  Total · {full:,} → {sent:,} · {full - sent:+,}")
    for p, k, n, f, s in rows:
        print(f"  {p}/{k} ×{n} · {f:,} → {s:,} · {f - s:+,}")
    first, n = d.execute(
        """select sum(not exists(select 1 from pairs b where b.ref=a.ref and b.op='page' and b.rowid>a.rowid and b.t<a.t+900)),count(*)
 from pairs a where a.op='read' and paged and full>=3000 and t between ? and ?""",
        (max(0, since - 900), now - 900),
    ).fetchone()
    if n:
        print(
            f"  Completed 15m windows without a follow-up · {first}/{n} eligible reads ({first / n:.1%})"
        )
    print(
        "Phase tags are approximate. Output reductions exclude client overhead and are not billing savings."
    )
    if m:
        print(
            "Last scan",
            datetime.datetime.fromtimestamp(m["last"]).isoformat(),
            "· file errors",
            m["errors"],
        )


def backfill(d, now):
    m = get(d, "settings") or {}
    since = m.get("until", now - 86400)
    errors = 0
    for a, path in files():
        try:
            st = path.stat()
            mt = st.st_mtime_ns
            if a == "Antigravity":
                try:
                    mt = max(mt, os.stat(str(path) + "-wal").st_mtime_ns)
                except FileNotFoundError:
                    pass  # A database may have no active WAL.
            if mt < (since - 3) * 10**9:
                continue
            k = (a, st.st_dev, st.st_ino, path.name)
            with d:
                if a == "Antigravity":
                    s = get(d, k)
                    ag(d, path, s, since, now, emit_usage=False)
                    put(d, k, s)
                else:
                    logs(d, path, a, {}, since, emit_usage=False)
        except FileNotFoundError:
            pass  # A session file can disappear during rotation.
        except (sqlite3.Error, OSError):
            errors += 1
    return errors


def main():
    p = argparse.ArgumentParser()
    g = p.add_mutually_exclusive_group()
    for a in ("tick", "all", "backfill"):
        g.add_argument("--" + a, action="store_true")
    g.add_argument("--minutes", type=int, default=15)
    args = p.parse_args()
    if args.minutes <= 0:
        p.error("minutes must be positive")
    d = connect()
    now = int(time.time())
    if args.tick or args.backfill:
        with (B / "lock").open("a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            if args.backfill:
                backfill(d, now)
            else:
                scan(d, now)
    else:
        report(d, now, 0 if args.all else args.minutes)


if __name__ == "__main__":
    main()
