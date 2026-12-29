#!/usr/bin/env python3
import argparse, datetime, fcntl, hashlib, json, os, re, sqlite3, stat, time
from pathlib import Path
from contextlib import closing
from functools import lru_cache
from wire import fields

os.umask(0o077)
B = Path(__file__).resolve().parent
H = Path.home()
MAX_SAMPLE = 1_048_576
_ENC_STATE = {"loaded": False, "enc": None}
_RE_REPEAT = re.compile(r"(.)\1{4095}")
_RE_HEREDOC = re.compile(r"<<-?[ \t]*['\"]?([A-Za-z_]\w*)['\"]?[^\n]*\n.*?\n[ \t]*\1(?=[ \t]*(?:\n|$))", re.S)
_RE_SHELL_ASSIGN = re.compile(r"^([A-Za-z_]\w*)=(.*)$", re.S)
_RE_SHELL_VAR = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
_RE_SED_CLAUSE_P = re.compile(r"^(\d+)(?:,(\d+|\$))?p$")
_RE_SED_CLAUSE_Q = re.compile(r"^(\d+)q$")
_RE_SHORT_NUM = re.compile(r"^-(\d+)$")
_RE_QUIET_LOG = re.compile(r"logs=(/[^\s\"'\\]+/\.codex/quiet-logs/[^\s\"'\\]+)")
_RE_TRUNC_JSON = re.compile(r'"original_token_count"\s*:\s*(\d+)\s*,\s*"output"\s*:\s*"((?:\\.|[^"\\])*)"')
_RE_TRUNC_WARN = re.compile(r"Warning: truncated output \(original token count: (\d+)\)")
_RE_RUNNING_SHELL = re.compile(r'Process running with session ID\b|"session_id"\s*:\s*\d+')
_RE_NONZERO_EXIT = re.compile(r'"exit_code"\s*:\s*-?[1-9]\d*|Process exited with code -?[1-9]\d*|^exec_command failed:')
_EXEC_TOOLS = frozenset({"exec", "exec_command", "shell", "shell_command", "local_shell", "bash", "container.exec"})
_PRKIT_OK_KEYS = frozenset({"head", "state", "version", "current", "items", "target", "actor", "changed", "ok", "timeout", "unchanged", "merged", "threads", "ci", "codex"})
_SKIP_ASSIGN_KEYS = frozenset({"cmd", "max_output_tokens", "yield_time_ms", "session_id", "offset", "limit", "radius"})
_SHELL_PREFIX_KW = frozenset({"time", "nice", "nohup", "command"})
_SHELL_COMPOUND_KW = frozenset({
    "if", "then", "else", "elif", "fi",
    "for", "while", "until", "do", "done",
    "case", "esac", "select", "function",
    "{", "}", "!", "[[", "]]",
})
_RE_JS_BRANCH = re.compile(
    r"\b(?:if|else|for|while|do|switch|try|catch|finally|function|return|throw)\b|\?|&&|\|\||=>"
)
_RE_JS_IDENT = re.compile(r"^[A-Za-z_$][\w$]*$")
_RE_DIRECT_PREAMBLE = re.compile(
    r"^\s*(?:\{\s*)?"
    r"(?:(?:return|(?:let|const|var)\s+([A-Za-z_$][\w$]*)\s*=)\s*)?"
    r"(?:[A-Za-z_$][\w$.]*\s*\(\s*|\(\s*)*(?:await\s+)?\(*\s*$"
)
_RE_VARIADIC_PRE_MAP = re.compile(
    r"^\s*(?:\{\s*)?"
    r"(?:for\s*\(\s*(?:let|const|var)\s+([A-Za-z_$][\w$]*)\s+of\s+)?"
    r"(?:(?:return|(?:let|const|var)\s+([A-Za-z_$][\w$]*)\s*=)\s*)?"
    r"(?:await\s+)?(?:Promise\.(?:all|allSettled)\s*\(\s*)?\(*\s*$"
)
_RE_VARIADIC_POST_MAP = re.compile(
    r"^\s*=>\s*(?:\{\s*)?"
    r"(?:(?:return|(?:let|const|var)\s+([A-Za-z_$][\w$]*)\s*=)\s*)?"
    r"(?:[A-Za-z_$][\w$.]*\s*\(\s*|\(\s*)*(?:await\s+)?\(*\s*$"
)
_RE_IIFE_PREAMBLE = re.compile(
    r"^\s*(?:\{\s*)?"
    r"(?:(?:return|(?:let|const|var)\s+([A-Za-z_$][\w$]*)\s*=)\s*)?"
    r"(?:[A-Za-z_$][\w$.]*\s*\(\s*)*(?:await\s+)?"
)
_RE_REMOTE_EXEC = re.compile(r"\b(?:ssh|scp|sftp|kubectl|docker|podman)\b")
_JS_GAP = r"(?:\s|/\*.*?\*/|//[^\n]*(?:\n|$))*"
_RE_LOAD_CALL = re.compile(rf"""^load{_JS_GAP}\(\s*(['"])(.*?)\1\s*\)$""", re.S)
_RE_LOAD_ANY = re.compile(rf"""\bload{_JS_GAP}\(\s*(['"])(.*?)\1\s*\)""", re.S)
_RE_LOAD_REPLACE = re.compile(rf"""^load{_JS_GAP}\(\s*(['"])(.*?)\1\s*\){_JS_GAP}\.{_JS_GAP}(replace|replaceAll){_JS_GAP}\((.*)\)$""", re.S)
_RE_JS_SPECIAL_REPL = re.compile(r"\$[$&'`0-9]")
_JS_NULL = "__NULL__"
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
    paged=None,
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
            baseline, paged_val = 0, 1
        else:
            baseline, paged_val = full_tok, 0
    else:
        baseline = full_tok
        if paged is not None:
            paged_val = int(bool(paged))
        else:
            paged_val = 1 if (ref is not None and op.startswith("focus-") and baseline == 0) else 0
    cur = d.execute(
        "insert into pairs values(?,?,?,?,?,?,?,?)",
        (t, op, phase_name, ref, baseline, sent_tok, paged_val, n),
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


def _skip_js_ws_and_comments(s, idx):
    n = len(s)
    while idx < n:
        ch = s[idx]
        if ch in (" ", "\t", "\r", "\n"):
            idx += 1
            continue
        if ch == "/" and idx + 1 < n:
            nxt = s[idx + 1]
            if nxt == "/":
                nl = s.find("\n", idx + 2)
                idx = n if nl == -1 else nl + 1
                continue
            if nxt == "*":
                end = s.find("*/", idx + 2)
                idx = n if end == -1 else end + 2
                continue
        break
    return idx


def _scan_js_string(s, idx):
    n = len(s)
    quote = s[idx]
    i = idx + 1
    out = []
    interpolated = False
    while i < n:
        ch = s[i]
        if ch == "\\":
            if i + 1 >= n:
                return n, None
            nxt = s[i + 1]
            if nxt == "\n":
                i += 2
                continue
            esc_map = {"n": "\n", "r": "\r", "t": "\t", "'": "'", '"': '"', "`": "`", "$": "$", "\\": "\\"}
            out.append(esc_map.get(nxt, nxt))
            i += 2
            continue
        if quote == "`" and ch == "$" and i + 1 < n and s[i + 1] == "{":
            interpolated = True
            i += 2
            depth = 1
            while i < n and depth > 0:
                c2 = s[i]
                if c2 in ("'", '"', "`"):
                    i, _ = _scan_js_string(s, i)
                    continue
                if c2 == "/" and i + 1 < n and s[i + 1] in ("/", "*"):
                    i = _skip_js_ws_and_comments(s, i)
                    continue
                if c2 == "{":
                    depth += 1
                elif c2 == "}":
                    depth -= 1
                i += 1
            if depth != 0:
                return n, None
            continue
        if ch == quote:
            return i + 1, (None if interpolated else "".join(out))
        out.append(ch)
        i += 1
    return n, None


def _scan_js_string_with_store(s, idx, js_store=None, allow_param=False):
    n = len(s)
    quote = s[idx]
    if quote != "`" or (js_store is None and not allow_param):
        return _scan_js_string(s, idx)
    i = idx + 1
    out = []
    interpolated = False
    while i < n:
        ch = s[i]
        if ch == "\\":
            if i + 1 >= n:
                return n, None
            nxt = s[i + 1]
            if nxt == "\n":
                i += 2
                continue
            esc_map = {"n": "\n", "r": "\r", "t": "\t", "'": "'", '"': '"', "`": "`", "$": "$", "\\": "\\"}
            out.append(esc_map.get(nxt, nxt))
            i += 2
            continue
        if ch == "$" and i + 1 < n and s[i + 1] == "{":
            inner_start = i + 2
            j = inner_start
            depth = 1
            while j < n and depth > 0:
                c2 = s[j]
                if c2 in ("'", '"', "`"):
                    j, _ = _scan_js_string(s, j)
                    continue
                if c2 == "/" and j + 1 < n and s[j + 1] in ("/", "*"):
                    j = _skip_js_ws_and_comments(s, j)
                    continue
                if c2 == "{":
                    depth += 1
                elif c2 == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if depth != 0:
                return n, None
            expr = s[inner_start:j].strip()
            i = j + 1
            lm = _RE_LOAD_CALL.match(expr)
            if lm and js_store is not None:
                ent = js_store.get(lm.group(2))
                if ent and ent.get("kind") == "str":
                    out.append(ent["val"])
                    continue
                if ent and ent.get("kind") in ("runner", "pending_runner") and allow_param and isinstance(ent.get("src"), str):
                    out.append(ent["src"])
                    continue
            if allow_param and _RE_JS_IDENT.match(expr):
                out.append(f"__TM_PARAM__({expr})")
                continue
            interpolated = True
            continue
        if ch == "`":
            return i + 1, (None if interpolated else "".join(out))
        out.append(ch)
        i += 1
    return n, None


def _split_js_balanced(s, sep=","):
    parts = []
    n = len(s)
    i = 0
    start = 0
    depth = 0
    while i < n:
        ch = s[i]
        if ch in ("'", '"', "`"):
            i, _ = _scan_js_string(s, i)
            continue
        if ch == "/" and i + 1 < n and s[i + 1] in ("/", "*"):
            i = _skip_js_ws_and_comments(s, i)
            continue
        if ch in ("{", "[", "("):
            depth += 1
        elif ch in ("}", "]", ")"):
            depth -= 1
            if depth < 0:
                return None
        elif ch == sep and depth == 0:
            parts.append(s[start:i])
            start = i + 1
        i += 1
    if depth != 0:
        return None
    parts.append(s[start:])
    return parts


def _split_js_call_args(s, open_paren_idx):
    n = len(s)
    i = open_paren_idx + 1
    depth = 1
    while i < n and depth > 0:
        ch = s[i]
        if ch in ("'", '"', "`"):
            i, _ = _scan_js_string(s, i)
            continue
        if ch == "/" and i + 1 < n and s[i + 1] in ("/", "*"):
            i = _skip_js_ws_and_comments(s, i)
            continue
        if ch in ("(", "{", "["):
            depth += 1
        elif ch in (")", "}", "]"):
            depth -= 1
            if depth == 0:
                inner = s[open_paren_idx + 1:i]
                if not inner.strip():
                    return i, []
                parts = _split_js_balanced(inner, ",")
                return (i, parts) if parts is not None else (-1, None)
        i += 1
    return -1, None


def _decode_js_expr(expr_str, js_store=None):
    parts = _split_js_balanced(expr_str, "+")
    if parts is None:
        return None
    chunks = []
    for raw_part in parts:
        pi = _skip_js_ws_and_comments(raw_part, 0)
        part = raw_part[pi:].strip()
        if not part:
            return None
        if part[0] in ("'", '"', "`"):
            end_p, val = _scan_js_string_with_store(part, 0, js_store=js_store)
            if val is None or _skip_js_ws_and_comments(part, end_p) != len(part) or "__TM_" in val:
                return None
            chunks.append(val)
            continue
        lm = _RE_LOAD_CALL.match(part)
        if lm and js_store is not None:
            ent = js_store.get(lm.group(2))
            if ent and ent.get("kind") == "str":
                chunks.append(ent["val"])
                continue
        return None
    return "".join(chunks)


def _scan_balanced_braces(s, open_idx):
    n = len(s)
    depth = 1
    i = open_idx + 1
    while i < n:
        ch = s[i]
        if ch in ("'", '"', "`"):
            i, _ = _scan_js_string(s, i)
            continue
        if ch == "/" and i + 1 < n and s[i + 1] in ("/", "*"):
            i = _skip_js_ws_and_comments(s, i)
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _parse_js_object_props(obj_body, js_store=None, spread_allow=None, raw_out=None):
    entries = _split_js_balanced(obj_body, ",")
    if entries is None:
        return None

    props = {}
    pre_props = {}
    post_props = {}
    seen_spread = False
    for raw_entry in entries:
        ei = _skip_js_ws_and_comments(raw_entry, 0)
        entry = raw_entry[ei:]
        if not entry.strip():
            continue
        if entry.startswith("..."):
            if spread_allow and entry[3:].strip() == spread_allow:
                if seen_spread:
                    pre_props.update(post_props)
                    post_props.clear()
                seen_spread = True
                if raw_out is not None:
                    raw_out["__TM_HAS_SPREAD__"] = "1"
                continue
            return None
        if entry.startswith("["):
            return None
        colon = -1
        j = 0
        ed = 0
        en = len(entry)
        while j < en:
            c2 = entry[j]
            if c2 in ("'", '"', "`"):
                j, _ = _scan_js_string(entry, j)
                continue
            if c2 == "/" and j + 1 < en and entry[j + 1] in ("/", "*"):
                j = _skip_js_ws_and_comments(entry, j)
                continue
            if c2 in ("{", "[", "("):
                ed += 1
            elif c2 in ("}", "]", ")"):
                ed -= 1
            elif c2 == ":" and ed == 0:
                colon = j
                break
            j += 1
        bucket = post_props if seen_spread else pre_props
        if colon == -1:
            ident = entry.strip()
            if _RE_JS_IDENT.match(ident):
                props[ident] = None
                bucket[ident] = None
                if raw_out is not None:
                    raw_out[ident] = ident
                continue
            return None
        raw_key = entry[:colon]
        ki = _skip_js_ws_and_comments(raw_key, 0)
        key_s = raw_key[ki:].strip()
        if not key_s:
            return None
        if key_s[0] in ("'", '"', "`"):
            k_end, k_val = _scan_js_string(key_s, 0)
            if k_val is None or _skip_js_ws_and_comments(key_s, k_end) != len(key_s):
                return None
            prop_key = k_val
        elif _RE_JS_IDENT.match(key_s):
            prop_key = key_s
        else:
            return None

        raw_val = entry[colon + 1:]
        vi = _skip_js_ws_and_comments(raw_val, 0)
        val_s = raw_val[vi:]
        if raw_out is not None:
            raw_out[prop_key] = val_s.strip()
        if not val_s:
            props[prop_key] = None
            bucket[prop_key] = None
            continue
        decoded = _decode_js_expr(val_s, js_store=js_store)
        if decoded is not None:
            val_v = decoded
        else:
            trimmed = val_s.strip()
            while trimmed.endswith("*/"):
                c_start = trimmed.rfind("/*")
                if c_start == -1:
                    break
                trimmed = trimmed[:c_start].strip()
            val_v = _JS_NULL if trimmed in ("undefined", "null") else None
        props[prop_key] = val_v
        bucket[prop_key] = val_v
    if raw_out is not None:
        raw_out["__TM_PRE_PROPS__"] = pre_props
        raw_out["__TM_POST_PROPS__"] = post_props
    return props


def _resolve_cwd_value(wv, default_cwd):
    if wv == _JS_NULL:
        return default_cwd, True
    if not isinstance(wv, str) or not wv:
        return None, False
    wv_exp = os.path.expanduser(wv)
    if os.path.isabs(wv_exp):
        return os.path.normpath(wv_exp), True
    if default_cwd:
        return os.path.normpath(os.path.join(default_cwd, wv_exp)), True
    return None, False


def _resolve_merged_runner_cwd(pre_cwd, call_cwd_props, post_cwd, default_cwd):
    merged = {**pre_cwd, **(call_cwd_props or {}), **post_cwd}
    for ck in ("workdir", "cwd"):
        if ck in merged:
            wv = merged[ck]
            if wv == _JS_NULL:
                continue
            return _resolve_cwd_value(wv, default_cwd)
    return default_cwd, True


def _validate_runner_prefix(prefix_str):
    if not isinstance(prefix_str, str):
        return None
    if not prefix_str or not prefix_str.strip():
        return ""
    if _RE_REMOTE_EXEC.search(prefix_str) or "__TM_" in prefix_str:
        return None
    stripped = prefix_str.rstrip(" \t\r")
    if not stripped.endswith((";", "\n")):
        return None
    segs = _lex_shell_commands(prefix_str)
    if not segs:
        return None
    for argv, p_op, n_op, has_redir in segs:
        if has_redir or p_op in ("|", "||", "&") or n_op in ("|", "||", "&"):
            return None
        _, rest = _strip_leading_assigns_and_env(argv)
        if rest:
            cmd0 = os.path.basename(rest[0])
            if cmd0 not in ("cd", "export", "umask", "set"):
                return None
    stripped_semi = stripped.rstrip("\n")
    return (stripped_semi if stripped_semi.endswith(";") else stripped_semi + ";") + " "


def _extract_runner_prefixed_expr(expr_str, param_name, js_store):
    raw_expr = expr_str.strip()
    if raw_expr == param_name:
        return ""
    if raw_expr.startswith("`") and raw_expr.endswith("`"):
        end_p, tpl = _scan_js_string_with_store(raw_expr, 0, js_store=js_store, allow_param=True)
        marker = f"__TM_PARAM__({param_name})"
        if tpl is not None and _skip_js_ws_and_comments(raw_expr, end_p) == len(raw_expr) and tpl.endswith(marker):
            prefix = tpl[:-len(marker)]
            if "__TM_" not in prefix:
                return _validate_runner_prefix(prefix)
        return None
    parts = _split_js_balanced(raw_expr, "+")
    if not parts or len(parts) < 2 or parts[-1].strip() != param_name:
        return None
    pref = _decode_js_expr("+".join(parts[:-1]), js_store=js_store)
    if pref is None:
        return None
    return _validate_runner_prefix(pref)


def _find_js_ident_call(src, needle, start=0):
    n = len(src)
    nlen = len(needle)
    i = start
    code_before = []
    while i < n:
        ch = src[i]
        if ch in ("'", '"', "`"):
            i, _ = _scan_js_string(src, i)
            code_before.append(" ")
            continue
        if ch == "/" and i + 1 < n and src[i + 1] in ("/", "*"):
            i = _skip_js_ws_and_comments(src, i)
            code_before.append(" ")
            continue
        if (
            src.startswith(needle, i)
            and (i == 0 or not (src[i - 1].isalnum() or src[i - 1] in ("_", "$")))
            and (i + nlen >= n or not (src[i + nlen].isalnum() or src[i + nlen] in ("_", "$")))
        ):
            j = _skip_js_ws_and_comments(src, i + nlen)
            return i, j, "".join(code_before)
        code_before.append(ch)
        i += 1
    return -1, -1, "".join(code_before)


def _has_js_ident_call(src, needle, start=0):
    pos = start
    n = len(src)
    while pos < n:
        idx, paren_idx, _ = _find_js_ident_call(src, needle, pos)
        if idx == -1:
            return False
        if paren_idx < n and src[paren_idx] == "(":
            return True
        pos = idx + len(needle)
    return False


def _split_top_level_arrow(fn_src):
    n = len(fn_src)
    i = 0
    depth = 0
    while i < n:
        ch = fn_src[i]
        if ch in ("'", '"', "`"):
            i, _ = _scan_js_string(fn_src, i)
            continue
        if ch == "/" and i + 1 < n and fn_src[i + 1] in ("/", "*"):
            i = _skip_js_ws_and_comments(fn_src, i)
            continue
        if ch in ("(", "[", "{"):
            depth += 1
        elif ch in (")", "]", "}"):
            depth -= 1
            if depth < 0:
                return None, None
        elif depth == 0 and fn_src.startswith("=>", i):
            return fn_src[:i], fn_src[i + 2:]
        i += 1
    return None, None


def _split_js_param_default(p_str):
    n = len(p_str)
    i = 0
    depth = 0
    while i < n:
        ch = p_str[i]
        if ch in ("'", '"', "`"):
            i, _ = _scan_js_string(p_str, i)
            continue
        if ch == "/" and i + 1 < n and p_str[i + 1] in ("/", "*"):
            i = _skip_js_ws_and_comments(p_str, i)
            continue
        if ch in ("(", "[", "{"):
            depth += 1
        elif ch in (")", "]", "}"):
            depth -= 1
            if depth < 0:
                return p_str.strip(), None
        elif (
            ch == "="
            and depth == 0
            and (i == 0 or p_str[i - 1] not in ("!", "<", ">", "="))
            and (i + 1 >= n or p_str[i + 1] not in ("=", ">"))
        ):
            return p_str[:i].strip(), p_str[i + 1:].strip()
        i += 1
    return p_str.strip(), None


def _compose_delegated_runner(
    base, added, call_args, opt_param, opt_def_kind, opt_defaults,
    cmd_default, fn_src, default_cwd, deps, js_store,
):
    merged_prefix = _validate_runner_prefix(base["prefix"] + added)
    if merged_prefix is None:
        return None
    for a in call_args[2:]:
        sa = a.strip()
        if not (sa in ("undefined", "null", "true", "false") or sa.isdigit()):
            return None
    base_has_spread = bool(base.get("has_opt_spread"))
    base_opt_defs = dict(base.get("opt_defaults") or {})
    if len(call_args) == 1 or call_args[1].strip() == "undefined":
        eff_pre_cwd = {**base["pre_cwd"], **(base_opt_defs if base_has_spread else {})}
        fwd_opts = False
        eff_opt_defaults = {}
    else:
        arg1 = call_args[1].strip()
        if arg1 in ("null", "true", "false") or arg1.isdigit():
            eff_pre_cwd = dict(base["pre_cwd"])
            fwd_opts = False
            eff_opt_defaults = {}
        elif opt_param and arg1 == opt_param:
            eff_pre_cwd = dict(base["pre_cwd"])
            fwd_opts = base_has_spread
            if not base_has_spread:
                eff_opt_defaults = {}
            elif opt_def_kind == "none":
                eff_opt_defaults = base_opt_defs
            elif opt_def_kind == "empty":
                eff_opt_defaults = {}
            else:
                eff_opt_defaults = dict(opt_defaults)
        elif arg1.startswith("{") and arg1.endswith("}"):
            in_props = _parse_js_object_props(arg1[1:-1], js_store=js_store)
            if in_props is None or "cmd" in in_props:
                return None
            in_cwd = {}
            for ck in ("workdir", "cwd"):
                if ck in in_props:
                    wv = in_props[ck]
                    if wv == _JS_NULL:
                        in_cwd[ck] = _JS_NULL
                    else:
                        _, ok_w = _resolve_cwd_value(wv, default_cwd)
                        if not ok_w:
                            return None
                        in_cwd[ck] = wv
            eff_pre_cwd = {**base["pre_cwd"], **(in_cwd if base_has_spread else {})}
            fwd_opts = False
            eff_opt_defaults = {}
        else:
            return None
    return {
        "kind": "runner",
        "prefix": merged_prefix,
        "pre_cwd": eff_pre_cwd,
        "post_cwd": dict(base["post_cwd"]),
        "variadic": False,
        "has_opt_spread": fwd_opts,
        "opt_defaults": eff_opt_defaults,
        "cmd_default": cmd_default,
        "src": fn_src,
        "def_cwd": default_cwd,
        "deps": deps,
    }


def _analyze_js_runner(fn_src, js_store, default_cwd, depth=0):
    if (
        depth > 3
        or not isinstance(fn_src, str)
        or "=>" not in fn_src
        or _RE_REMOTE_EXEC.search(fn_src)
        or _has_js_ident_call(fn_src, "store")
    ):
        return None
    header, body = _split_top_level_arrow(fn_src)
    if header is None:
        return None
    h = header.strip()
    if h.startswith("async") and (len(h) == 5 or not (h[5].isalnum() or h[5] in ("_", "$"))):
        h = h[5:].strip()
    if h.startswith("("):
        close_h, h_raw_parts = _split_js_call_args(h, 0)
        if close_h != len(h) - 1 or h_raw_parts is None:
            return None
        h_parts = [p for p in h_raw_parts if p.strip()]
    else:
        h_parts = [h] if h else []
    if not h_parts:
        return None
    variadic = False
    params = []
    cmd_default = None
    opt_def_kind = "none"
    opt_defaults = {}
    for idx, hp in enumerate(h_parts):
        if variadic:
            return None
        p_str = hp.strip()
        if p_str.startswith("..."):
            if idx != 0:
                return None
            p_name, p_def = _split_js_param_default(p_str[3:].strip())
            if p_def is not None or not _RE_JS_IDENT.match(p_name):
                return None
            variadic = True
            params.append(p_name)
            continue
        p_name, p_def = _split_js_param_default(p_str)
        if not _RE_JS_IDENT.match(p_name):
            return None
        params.append(p_name)
        if p_def is not None:
            if idx == 0:
                if p_def == "undefined":
                    cmd_default = None
                else:
                    dec_cmd = _decode_js_expr(p_def, js_store=js_store)
                    if dec_cmd is None or not dec_cmd or _RE_REMOTE_EXEC.search(dec_cmd):
                        return None
                    cmd_default = dec_cmd
            elif idx == 1:
                if p_def == "undefined":
                    opt_def_kind = "none"
                elif (
                    p_def in ("null", "true", "false")
                    or p_def.isdigit()
                    or _decode_js_expr(p_def, js_store=js_store) is not None
                ):
                    opt_def_kind = "empty"
                elif p_def.startswith("{") and p_def.endswith("}"):
                    d_props = _parse_js_object_props(p_def[1:-1], js_store=js_store)
                    if d_props is None or "cmd" in d_props:
                        return None
                    for ck in ("workdir", "cwd"):
                        if ck in d_props:
                            wv = d_props[ck]
                            if wv == _JS_NULL:
                                opt_defaults[ck] = _JS_NULL
                            else:
                                _, ok_w = _resolve_cwd_value(wv, default_cwd)
                                if not ok_w:
                                    return None
                                opt_defaults[ck] = wv
                    opt_def_kind = "obj"
                else:
                    return None
            else:
                if not (
                    p_def in ("undefined", "null", "true", "false")
                    or p_def.isdigit()
                    or _decode_js_expr(p_def, js_store=js_store) is not None
                ):
                    return None
    param = params[0]
    opt_param = params[1] if len(params) > 1 else None
    body_s = body.strip()
    deps = frozenset(m.group(2) for m in _RE_LOAD_ANY.finditer(fn_src))

    m_iife = _RE_IIFE_PREAMBLE.match(body_s) if not variadic else None
    b_trim = body_s[m_iife.end():] if m_iife else ""
    if (
        not variadic
        and m_iife
        and (not m_iife.group(1) or m_iife.group(1) not in params)
        and not any(re.search(rf"\b{re.escape(p)}\b", body_s[:m_iife.end()]) for p in params)
        and b_trim.startswith("(")
    ):
        close_fn, _ = _split_js_call_args(b_trim, 0)
        if close_fn != -1 and "=>" in b_trim[1:close_fn]:
            after = _skip_js_ws_and_comments(b_trim, close_fn + 1)
            if after < len(b_trim) and b_trim[after] == "(":
                close_call, call_args = _split_js_call_args(b_trim, after)
                if close_call != -1 and call_args:
                    rest_after = b_trim[close_call + 1:]
                    if _has_js_ident_call(rest_after, "tools.exec_command") or _has_js_ident_call(rest_after, "eval"):
                        return None
                    base = _analyze_js_runner(b_trim[1:close_fn].strip(), js_store, default_cwd, depth=depth + 1)
                    if not base or base.get("variadic"):
                        return None
                    added = _extract_runner_prefixed_expr(call_args[0], param, js_store)
                    if added is None:
                        return None
                    return _compose_delegated_runner(
                        base, added, call_args, opt_param, opt_def_kind, opt_defaults,
                        cmd_default, fn_src, default_cwd, deps, js_store,
                    )

    if "tools.exec_command" in body_s:
        idx, paren_idx, code_before = _find_js_ident_call(body_s, "tools.exec_command")
        if idx == -1 or paren_idx >= len(body_s) or body_s[paren_idx] != "(":
            return None
        cmd_param = param
        is_variadic = False
        if variadic:
            if ".map(" not in body_s:
                return None
            mm = re.search(rf"\b{re.escape(param)}\.map\(\s*(?:async\s+)?(\(\s*[A-Za-z_$][\w$]*\s*\)|[A-Za-z_$][\w$]*)", code_before)
            if not mm:
                return None
            cmd_param = mm.group(1).strip("() \t\r\n")
            pre_map = code_before[:mm.start()]
            post_map = code_before[mm.end():]
            m_pre = _RE_VARIADIC_PRE_MAP.match(pre_map)
            m_post = _RE_VARIADIC_POST_MAP.match(post_map)
            if (
                not m_pre
                or not m_post
                or (m_post.group(1) and m_post.group(1) == cmd_param)
                or re.search(rf"\b{re.escape(cmd_param)}\b", post_map)
            ):
                return None
            is_variadic = True
        else:
            m_pre = _RE_DIRECT_PREAMBLE.match(code_before)
            if (
                not m_pre
                or (m_pre.group(1) and m_pre.group(1) in params)
                or any(re.search(rf"\b{re.escape(p)}\b", code_before) for p in params)
            ):
                return None
        obj_idx = _skip_js_ws_and_comments(body_s, paren_idx + 1)
        if obj_idx >= len(body_s) or body_s[obj_idx] != "{":
            return None
        close_brace = _scan_balanced_braces(body_s, obj_idx)
        if close_brace == -1:
            return None
        if _has_js_ident_call(body_s, "tools.exec_command", close_brace + 1) or _has_js_ident_call(body_s, "eval"):
            return None
        raw_out = {}
        props = _parse_js_object_props(
            body_s[obj_idx + 1:close_brace], js_store=js_store, spread_allow=opt_param, raw_out=raw_out,
        )
        if props is None or "cmd" not in raw_out:
            return None
        prefix = _extract_runner_prefixed_expr(raw_out["cmd"], cmd_param, js_store)
        if prefix is None:
            return None
        pre_p = raw_out.get("__TM_PRE_PROPS__", {})
        post_p = raw_out.get("__TM_POST_PROPS__", {})
        pre_cwd = {}
        post_cwd = {}
        for src_d, dst_d in ((pre_p, pre_cwd), (post_p, post_cwd)):
            for ck in ("workdir", "cwd"):
                if ck in src_d:
                    wv = src_d[ck]
                    if wv == _JS_NULL:
                        dst_d[ck] = _JS_NULL
                    else:
                        _, ok_w = _resolve_cwd_value(wv, default_cwd)
                        if not ok_w:
                            return None
                        dst_d[ck] = wv
        has_spread = bool(raw_out.get("__TM_HAS_SPREAD__"))
        return {
            "kind": "runner",
            "prefix": prefix,
            "pre_cwd": pre_cwd,
            "post_cwd": post_cwd,
            "variadic": is_variadic,
            "has_opt_spread": has_spread,
            "opt_defaults": (dict(opt_defaults) if has_spread else {}),
            "cmd_default": cmd_default,
            "src": fn_src,
            "def_cwd": default_cwd,
            "deps": deps,
        }

    if variadic:
        return None
    e_idx, e_paren, e_before = _find_js_ident_call(body_s, "eval")
    if e_idx == -1 or e_paren >= len(body_s) or body_s[e_paren] != "(":
        return None
    m_pre = _RE_DIRECT_PREAMBLE.match(e_before)
    if (
        not m_pre
        or (m_pre.group(1) and m_pre.group(1) in params)
        or any(re.search(rf"\b{re.escape(p)}\b", e_before) for p in params)
    ):
        return None
    close_e, e_args = _split_js_call_args(body_s, e_paren)
    if close_e == -1 or not e_args or len(e_args) != 1:
        return None
    lm = _RE_LOAD_CALL.match(e_args[0].strip())
    if not lm:
        return None
    base_key = lm.group(2)
    base = js_store.get(base_key)
    if not base or base.get("kind") != "runner" or base.get("variadic"):
        return None
    after = _skip_js_ws_and_comments(body_s, close_e + 1)
    while after < len(body_s) and body_s[after] == ")":
        after = _skip_js_ws_and_comments(body_s, after + 1)
    if after >= len(body_s) or body_s[after] != "(":
        return None
    close_call, call_args = _split_js_call_args(body_s, after)
    if close_call == -1 or not call_args:
        return None
    rest_after = body_s[close_call + 1:]
    if _has_js_ident_call(rest_after, "eval") or _has_js_ident_call(rest_after, "tools.exec_command"):
        return None
    added = _extract_runner_prefixed_expr(call_args[0], param, js_store)
    if added is None:
        return None
    return _compose_delegated_runner(
        base, added, call_args, opt_param, opt_def_kind, opt_defaults,
        cmd_default, fn_src, default_cwd, deps, js_store,
    )


def _refresh_store_dependents(changed_key, js_store):
    queue = [changed_key]
    q_idx = 0
    visits = {}
    while q_idx < len(queue):
        cur_k = queue[q_idx]
        q_idx += 1
        for rk in list(js_store.keys()):
            rent = js_store.get(rk)
            if not rent or rk == cur_k or rent.get("kind") not in ("runner", "pending_runner"):
                continue
            if cur_k not in rent.get("deps", ()):
                continue
            visits[rk] = visits.get(rk, 0) + 1
            if visits[rk] > 8:
                js_store.pop(rk, None)
                queue.append(rk)
                continue
            was_runner = rent.get("kind") == "runner"
            re_r = _analyze_js_runner(rent.get("src"), js_store, rent.get("def_cwd"))
            if re_r:
                js_store[rk] = re_r
                queue.append(rk)
            else:
                if rent.get("deps"):
                    js_store[rk] = {
                        "kind": "pending_runner",
                        "src": rent.get("src"),
                        "def_cwd": rent.get("def_cwd"),
                        "deps": rent.get("deps"),
                    }
                else:
                    js_store.pop(rk, None)
                if was_runner:
                    queue.append(rk)


def _update_js_store(js_src, js_store, default_cwd):
    if not isinstance(js_src, str) or "store" not in js_src:
        return False
    n = len(js_src)
    i = 0
    depth = 0
    tainted = False
    code_buf = []
    did_touch = False
    while i < n:
        ch = js_src[i]
        if ch in ("'", '"', "`"):
            i, _ = _scan_js_string(js_src, i)
            code_buf.append(" ")
            continue
        if ch == "/" and i + 1 < n and js_src[i + 1] in ("/", "*"):
            i = _skip_js_ws_and_comments(js_src, i)
            code_buf.append(" ")
            continue
        if (
            js_src.startswith("store", i)
            and (i == 0 or not (js_src[i - 1].isalnum() or js_src[i - 1] in ("_", "$")))
            and (i + 5 >= n or not (js_src[i + 5].isalnum() or js_src[i + 5] in ("_", "$")))
        ):
            paren_idx = _skip_js_ws_and_comments(js_src, i + 5)
            if paren_idx < n and js_src[paren_idx] == "(":
                did_touch = True
                if not tainted and _RE_JS_BRANCH.search("".join(code_buf)):
                    tainted = True
                code_buf.clear()
                close_p, args = _split_js_call_args(js_src, paren_idx)
                if close_p == -1:
                    js_store.clear()
                    return True
                i = close_p + 1
                if not args:
                    js_store.clear()
                    return True
                k_str = args[0].strip()
                k_end, key_name = (_scan_js_string(k_str, 0) if k_str and k_str[0] in ("'", '"', "`") else (0, None))
                if key_name is None or _skip_js_ws_and_comments(k_str, k_end) != len(k_str):
                    js_store.clear()
                    return True
                if tainted or depth > 0 or len(args) < 2:
                    js_store.pop(key_name, None)
                    _refresh_store_dependents(key_name, js_store)
                    continue
                val_arg = args[1].strip()
                if not val_arg:
                    js_store.pop(key_name, None)
                    _refresh_store_dependents(key_name, js_store)
                    continue
                if val_arg[0] in ("'", '"', "`"):
                    v_end, dec_v = _scan_js_string_with_store(val_arg, 0, js_store=js_store, allow_param=True)
                    if dec_v is not None and _skip_js_ws_and_comments(val_arg, v_end) == len(val_arg):
                        if "=>" in dec_v:
                            runner = _analyze_js_runner(dec_v, js_store, default_cwd)
                            if runner:
                                js_store[key_name] = runner
                            else:
                                r_deps = frozenset(m.group(2) for m in _RE_LOAD_ANY.finditer(dec_v))
                                if r_deps:
                                    js_store[key_name] = {
                                        "kind": "pending_runner",
                                        "src": dec_v,
                                        "def_cwd": default_cwd,
                                        "deps": r_deps,
                                    }
                                else:
                                    js_store.pop(key_name, None)
                        elif "__TM_" not in dec_v:
                            js_store[key_name] = {"kind": "str", "val": dec_v}
                        else:
                            js_store.pop(key_name, None)
                    else:
                        js_store.pop(key_name, None)
                    _refresh_store_dependents(key_name, js_store)
                    continue
                rm = _RE_LOAD_REPLACE.match(val_arg)
                if rm:
                    src_key, method, r_raw = rm.group(2), rm.group(3), rm.group(4)
                    ent = js_store.get(src_key)
                    r_parts = _split_js_balanced(r_raw, ",")
                    if ent and r_parts and len(r_parts) == 2:
                        old_s = _decode_js_expr(r_parts[0], js_store=js_store)
                        new_s = _decode_js_expr(r_parts[1], js_store=js_store)
                        if old_s is not None and new_s is not None and not _RE_JS_SPECIAL_REPL.search(new_s):
                            base_txt = (
                                ent.get("src")
                                if ent["kind"] in ("runner", "pending_runner")
                                else ent.get("val")
                            )
                            if isinstance(base_txt, str):
                                count_arg = 1 if method == "replace" else -1
                                new_txt = base_txt.replace(old_s, new_s, count_arg)
                                if "=>" in new_txt:
                                    r_cwd = (
                                        ent.get("def_cwd")
                                        if ent["kind"] in ("runner", "pending_runner")
                                        else default_cwd
                                    )
                                    runner = _analyze_js_runner(new_txt, js_store, r_cwd)
                                    if runner:
                                        js_store[key_name] = runner
                                    else:
                                        r_deps = frozenset(m.group(2) for m in _RE_LOAD_ANY.finditer(new_txt))
                                        if r_deps:
                                            js_store[key_name] = {
                                                "kind": "pending_runner",
                                                "src": new_txt,
                                                "def_cwd": r_cwd,
                                                "deps": r_deps,
                                            }
                                        else:
                                            js_store.pop(key_name, None)
                                elif "__TM_" not in new_txt:
                                    js_store[key_name] = {"kind": "str", "val": new_txt}
                                else:
                                    js_store.pop(key_name, None)
                                _refresh_store_dependents(key_name, js_store)
                                continue
                js_store.pop(key_name, None)
                _refresh_store_dependents(key_name, js_store)
                continue
        if ch in ("{", "(", "["):
            depth += 1
        elif ch in ("}", ")", "]"):
            depth = max(0, depth - 1)
        code_buf.append(ch)
        i += 1
    return did_touch


def _collect_js_call_cwd_props(extra_args, default_cwd, js_store, has_opt_spread, opt_defaults=None):
    call_props = (
        dict(opt_defaults or {})
        if has_opt_spread and (not extra_args or extra_args[0].strip() in ("", "undefined"))
        else {}
    )
    for extra_idx, extra in enumerate(extra_args):
        s = extra.strip()
        if not s or s in ("undefined", "null", "true", "false") or s.isdigit():
            continue
        if extra_idx == 0 and has_opt_spread and s.startswith("{") and s.endswith("}"):
            props = _parse_js_object_props(s[1:-1], js_store=js_store)
            if props is None or "cmd" in props:
                return None, False
            for ck in ("workdir", "cwd"):
                if ck in props:
                    wv = props[ck]
                    if wv == _JS_NULL:
                        call_props[ck] = _JS_NULL
                    else:
                        rw, ok_w = _resolve_cwd_value(wv, default_cwd)
                        if not ok_w:
                            return None, False
                        call_props[ck] = rw
            continue
        return None, False
    return call_props, True


def _unwrap_shell_calls(cmd, default_cwd, js_store=None):
    if not isinstance(cmd, str) or not cmd:
        return []
    has_exec_call = _has_js_ident_call(cmd, "tools.exec_command")
    has_eval_call = _has_js_ident_call(cmd, "eval")
    has_store_call = _has_js_ident_call(cmd, "store")
    if (
        not has_exec_call
        and not has_eval_call
        and not has_store_call
        and not cmd.lstrip().startswith("// @exec")
    ):
        return [(cmd, default_cwd)]
    if not has_exec_call and ((js_store is None and not has_store_call) or not has_eval_call):
        return []
    cur_store = dict(js_store) if js_store is not None else {}
    calls = []
    code_parts = []
    n = len(cmd)
    i = 0
    needle = "tools.exec_command"
    nlen = len(needle)
    while i < n:
        ch = cmd[i]
        if ch in ("'", '"', "`"):
            i, _ = _scan_js_string(cmd, i)
            code_parts.append(" ")
            continue
        if ch == "/" and i + 1 < n and cmd[i + 1] in ("/", "*"):
            i = _skip_js_ws_and_comments(cmd, i)
            code_parts.append(" ")
            continue
        if (
            cmd.startswith("store", i)
            and (i == 0 or not (cmd[i - 1].isalnum() or cmd[i - 1] in ("_", "$")))
            and (i + 5 >= n or not (cmd[i + 5].isalnum() or cmd[i + 5] in ("_", "$")))
        ):
            j = _skip_js_ws_and_comments(cmd, i + 5)
            if j < n and cmd[j] == "(":
                close_s, _ = _split_js_call_args(cmd, j)
                if close_s != -1:
                    _update_js_store(cmd[i:close_s + 1], cur_store, default_cwd)
                    i = close_s + 1
                    code_parts.append(" ")
                    continue
        if (
            cmd.startswith(needle, i)
            and (i == 0 or not (cmd[i - 1].isalnum() or cmd[i - 1] in ("_", "$")))
            and (i + nlen >= n or not (cmd[i + nlen].isalnum() or cmd[i + nlen] in ("_", "$")))
        ):
            j = _skip_js_ws_and_comments(cmd, i + nlen)
            if j >= n or cmd[j] != "(":
                return []
            j = _skip_js_ws_and_comments(cmd, j + 1)
            if j >= n or cmd[j] != "{":
                return []
            close_brace = _scan_balanced_braces(cmd, j)
            if close_brace == -1:
                return []
            obj_body = cmd[j + 1:close_brace]
            props = _parse_js_object_props(obj_body, js_store=cur_store)
            end_after = _skip_js_ws_and_comments(cmd, close_brace + 1)
            if end_after < n and cmd[end_after] == ")":
                end_after += 1
            i = end_after
            if props is None:
                continue
            sub_cmd = props.get("cmd")
            if not isinstance(sub_cmd, str) or not sub_cmd or sub_cmd == _JS_NULL:
                continue
            call_cwd = default_cwd
            skip_call = False
            for ck in ("workdir", "cwd"):
                if ck in props:
                    wv = props[ck]
                    if wv == _JS_NULL:
                        continue
                    if not isinstance(wv, str) or not wv:
                        skip_call = True
                        break
                    wv_exp = os.path.expanduser(wv)
                    if os.path.isabs(wv_exp):
                        call_cwd = os.path.normpath(wv_exp)
                    elif default_cwd:
                        call_cwd = os.path.normpath(os.path.join(default_cwd, wv_exp))
                    else:
                        skip_call = True
                    break
            if not skip_call:
                calls.append((sub_cmd, call_cwd))
            continue
        if (
            cur_store
            and cmd.startswith("eval", i)
            and (i == 0 or not (cmd[i - 1].isalnum() or cmd[i - 1] in ("_", "$")))
            and (i + 4 >= n or not (cmd[i + 4].isalnum() or cmd[i + 4] in ("_", "$")))
        ):
            j = _skip_js_ws_and_comments(cmd, i + 4)
            if j < n and cmd[j] == "(":
                close_e, e_args = _split_js_call_args(cmd, j)
                after_e = _skip_js_ws_and_comments(cmd, close_e + 1) if close_e != -1 else -1
                if close_e != -1 and e_args and len(e_args) == 1 and after_e < n and cmd[after_e] == "(":
                    lm = _RE_LOAD_CALL.match(e_args[0].strip())
                    close_c, c_args = _split_js_call_args(cmd, after_e)
                    if lm and close_c != -1 and c_args is not None:
                        i = close_c + 1
                        runner = cur_store.get(lm.group(2))
                        if not runner or runner.get("kind") != "runner":
                            continue
                        eff_base_cwd, ok_base = _resolve_merged_runner_cwd(
                            runner["pre_cwd"], None, runner["post_cwd"], default_cwd,
                        )
                        if runner.get("variadic"):
                            if ok_base:
                                for carg in c_args:
                                    sub_c = _decode_js_expr(carg, js_store=cur_store)
                                    if sub_c and not _RE_REMOTE_EXEC.search(sub_c):
                                        calls.append((runner["prefix"] + sub_c, eff_base_cwd))
                        elif c_args or runner.get("cmd_default"):
                            sub_c = (
                                runner.get("cmd_default")
                                if (not c_args or c_args[0].strip() in ("", "undefined"))
                                else _decode_js_expr(c_args[0], js_store=cur_store)
                            )
                            call_props, ok_opts = _collect_js_call_cwd_props(
                                c_args[1:], default_cwd, cur_store,
                                bool(runner.get("has_opt_spread")), runner.get("opt_defaults"),
                            )
                            if ok_opts and sub_c and not _RE_REMOTE_EXEC.search(sub_c):
                                eff_cwd, ok_cwd = _resolve_merged_runner_cwd(
                                    runner["pre_cwd"], call_props, runner["post_cwd"], default_cwd,
                                )
                                if ok_cwd:
                                    calls.append((runner["prefix"] + sub_c, eff_cwd))
                        continue
        code_parts.append(ch)
        i += 1
    if _RE_JS_BRANCH.search("".join(code_parts)):
        return []
    return calls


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
                elif cleaned[i] == "`" or (cleaned[i] == "$" and i + 1 < n and cleaned[i + 1] == "("):
                    return None
                else:
                    buf.append(cleaned[i])
                    i += 1
            if i >= n:
                return None
            i += 1
            continue
        if ch == "`" or ch in ("(", ")") or (ch in ("$", "<", ">") and i + 1 < n and cleaned[i + 1] == "("):
            return None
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
        if ch in ("\n", ";", "&", "|"):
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
            fd_word = None
            if in_word:
                w = "".join(buf)
                buf.clear()
                in_word = False
                if w.isdigit():
                    fd_word = w
                else:
                    tokens.append(("word", w))
            if ch == ">" and fd_word != "2":
                tokens.append(("stdout_redir", ">"))
            if i + 2 < n and cleaned[i + 1] == "&" and cleaned[i + 2].isdigit():
                i += 3
                continue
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
    cur_redir = False
    skip_next_word = False
    for kind, val in tokens:
        if kind == "stdout_redir":
            cur_redir = True
            continue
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
            segments.append((cur, prev_op, val, cur_redir))
            cur = []
            cur_redir = False
        prev_op = val
    if cur:
        segments.append((cur, prev_op, "", cur_redir))

    if depth == 0:
        expanded = []
        for argv, p_op, n_op, has_redir in segments:
            _, rest = _strip_leading_assigns_and_env(argv)
            if (
                len(rest) >= 3
                and os.path.basename(rest[0]) in ("sh", "bash", "zsh")
                and rest[1] in ("-c", "-lc")
            ):
                inner = _lex_shell_commands(rest[2], depth=1)
                if inner is None:
                    return None
                if inner:
                    for idx, (i_argv, i_p, i_n, i_redir) in enumerate(inner):
                        expanded.append((
                            i_argv,
                            p_op if idx == 0 else i_p,
                            n_op if idx == len(inner) - 1 else i_n,
                            has_redir or i_redir,
                        ))
                    continue
            expanded.append((argv, p_op, n_op, has_redir))
        return expanded
    return segments


def _expand_shell_val(val, vmap, home_s, tilde=True):
    if "$" in val:
        def _repl(m):
            name = m.group(1) or m.group(2)
            if vmap and name in vmap:
                return vmap[name]
            if name == "HOME":
                return home_s
            return m.group(0)
        val = _RE_SHELL_VAR.sub(_repl, val)
    if tilde and (val == "~" or val.startswith("~/")):
        val = home_s + val[1:]
    return val


def _update_vmap(args, vmap, default_cwd=None):
    if not isinstance(args, str) or "=" not in args:
        return
    calls = _unwrap_shell_calls(args, default_cwd)
    if len(calls) != 1 or calls[0][1] != default_cwd:
        return
    segs = _lex_shell_commands(calls[0][0])
    if not segs:
        return
    for argv, p_op, n_op, has_redir in segs:
        if has_redir or p_op in ("||", "&") or n_op in ("||", "&"):
            return
        if argv[0] in _SHELL_COMPOUND_KW or argv[-1] in ("}", "fi", "done", "esac", "]]"):
            return
    home_s = str(H)
    for argv, _, _, _ in segs:
        assigns, rest = _strip_leading_assigns_and_env(argv)
        if rest or not assigns:
            continue
        for k, v in assigns:
            if k in _SKIP_ASSIGN_KEYS:
                continue
            vmap[k] = _expand_shell_val(v, vmap, home_s)


def _resolve_local_path(raw_p, cwd, vmap, allow_dir=False):
    if not isinstance(raw_p, str):
        return None
    raw_p = raw_p.strip("'\"`")
    if not raw_p or (not allow_dir and raw_p.startswith("-")):
        return None
    if "$" in raw_p:
        raw_p = _expand_shell_val(raw_p, vmap, str(H), tilde=False)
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
                if isinstance(obj.get("bytes"), int) and obj["bytes"] > MAX_SAMPLE:
                    continue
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
                            paged=obj.get("next") is not None,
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
        if a in ("-i", "--in-place", "-s", "--separate") or a.startswith("--in-place="):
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
            if "i" in flags or "s" in flags:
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
    clauses = []
    has_p = False
    for part in script.split(";"):
        clause = part.strip()
        if not clause:
            continue
        mp = _RE_SED_CLAUSE_P.match(clause)
        if mp:
            a_raw = int(mp.group(1))
            b_raw = len_inf = mp.group(2) if mp.group(2) is not None else str(a_raw)
            b_val = "$" if len_inf == "$" else int(b_raw)
            if a_raw < 1 or (b_val != "$" and b_val < a_raw):
                return None
            clauses.append(("p", a_raw, b_val))
            has_p = True
            continue
        mq = _RE_SED_CLAUSE_Q.match(clause)
        if mq:
            q_ln = int(mq.group(1))
            if q_ln < 1:
                return None
            clauses.append(("q", q_ln, q_ln))
            continue
        return None
    if not has_p:
        return None
    return clauses, files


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
            val = args[i + 1]
            if not val.isdigit():
                return None
            n_ln = int(val)
            i += 2
            continue
        if a.startswith("--lines="):
            val = a.split("=", 1)[1]
            if not val.isdigit():
                return None
            n_ln = int(val)
            i += 1
            continue
        if a.startswith("-n") and len(a) > 2:
            val = a[2:]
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


def measure_shell(d, cmd, out_text, t, client, sid, call_key, cwd=None, vmap=None, raw_sid=None, js_store=None):
    if encoder() is None:
        return False
    if isinstance(out_text, str) and _RE_RUNNING_SHELL.search(out_text):
        return False
    recorded = False
    if isinstance(cmd, str) and cmd and not (isinstance(out_text, str) and _RE_NONZERO_EXIT.search(out_text)):
        unwrapped = _unwrap_shell_calls(cmd, cwd, js_store=js_store)
        full_cats = set()
        exec_cmds = []
        disqualified = not unwrapped
        home_s = str(H)
        for sub_cmd, sub_cwd in unwrapped:
            local_vmap = dict(vmap or {})
            segments = _lex_shell_commands(sub_cmd)
            if not segments:
                disqualified = True
                break
            cur_cwd = sub_cwd
            prev_can_chain_and = False
            for argv, p_op, n_op, has_redir in segments:
                if p_op in ("||", "&") or n_op in ("||", "&"):
                    disqualified = True
                    break
                if argv[0] in _SHELL_COMPOUND_KW or argv[-1] in ("}", "fi", "done", "esac", "]]"):
                    disqualified = True
                    break
                assigns, rest = _strip_leading_assigns_and_env(argv)
                if p_op == "&&" and not prev_can_chain_and:
                    disqualified = True
                    break
                if not rest:
                    if not has_redir:
                        for k, v in assigns:
                            if k in _SKIP_ASSIGN_KEYS:
                                continue
                            local_vmap[k] = _expand_shell_val(v, local_vmap, home_s)
                    prev_can_chain_and = bool(assigns)
                    continue
                cmd_vmap = dict(local_vmap)
                while rest and rest[0] in _SHELL_PREFIX_KW and len(rest) > 1 and not rest[1].startswith("-"):
                    rest = rest[1:]
                prog_raw = rest[0]
                prog = os.path.basename(prog_raw)
                args = rest[1:]
                if prog_raw in _SHELL_COMPOUND_KW or prog in _SHELL_COMPOUND_KW or prog == "ssh":
                    disqualified = True
                    break
                if (
                    ((prog == "export" and args and all(not a.startswith("-") for a in args))
                     or (prog == "umask" and len(args) == 1 and not args[0].startswith("-")))
                    and p_op != "|"
                    and n_op != "|"
                    and not has_redir
                ):
                    if prog == "export":
                        pending_exports = []
                        for a in args:
                            am = _RE_SHELL_ASSIGN.match(a)
                            if am and am.group(1) not in _SKIP_ASSIGN_KEYS:
                                pending_exports.append(
                                    (am.group(1), _expand_shell_val(am.group(2), cmd_vmap, home_s))
                                )
                        for k, v in pending_exports:
                            local_vmap[k] = v
                    prev_can_chain_and = True
                    continue
                if prog == "cd" and p_op != "|" and n_op != "|":
                    target_dir = args[0] if args else home_s
                    cur_cwd = _resolve_local_path(target_dir, cur_cwd, cmd_vmap, allow_dir=True)
                    prev_can_chain_and = cur_cwd is not None
                    continue
                prev_can_chain_and = False
                if prog == "cat" and n_op != "|" and not has_redir:
                    for a in args:
                        if not a.startswith("-"):
                            rp = _resolve_local_path(a, cur_cwd, cmd_vmap)
                            if rp:
                                full_cats.add(rp)
                exec_cmds.append((prog, args, p_op, n_op, has_redir, cur_cwd, cmd_vmap, sub_cmd))
            if disqualified:
                break

        if not disqualified and exec_cmds:
            has_nonempty_out = bool(isinstance(out_text, str) and out_text.strip())
            is_single_cmd = len(exec_cmds) == 1
            out_tok_full = count_tokens(out_text) if (is_single_cmd and has_nonempty_out) else None
            file_cache = {}

            def cached_read(fp):
                if fp not in file_cache:
                    file_cache[fp] = read_local_text(fp)
                return file_cache[fp]

            def rec_or_exists(op, seed, ft, st_tok, ref, dedup_ref=True):
                if record_auto_pair(d, t, op, "other", client, sid, seed, ft, st_tok, ref=ref, dedup_ref=dedup_ref):
                    return True
                return _auto_digest_exists(d, client, sid, seed)

            for idx, (prog, args, p_op, n_op, has_redir, c_cwd, c_vmap, sub_cmd) in enumerate(exec_cmds):
                if p_op == "|" or has_redir:
                    continue
                pr_args = None
                if prog in ("prkit", "prkit_cli.py", "prkit-cli"):
                    pr_args = args
                elif prog.startswith("python") and len(args) >= 2 and args[0] == "-m" and args[1] == "prkit":
                    pr_args = args[2:]
                elif prog.startswith("python") and args and os.path.basename(args[0]) in ("prkit", "prkit_cli.py", "prkit-cli"):
                    pr_args = args[1:]
                if pr_args is not None:
                    if _measure_unwrapped_prkit_argv(d, pr_args, sub_cmd, out_text, t, client, sid, call_key, raw_sid=raw_sid):
                        recorded = True
                    continue
                if not has_nonempty_out:
                    continue
                if prog == "sed":
                    parsed = _parse_sed_slice(args)
                    if not parsed:
                        continue
                    clauses, file_args = parsed
                    resolved_files = []
                    all_ok = True
                    for fidx, raw_fp in enumerate(file_args):
                        fp = _resolve_local_path(raw_fp, c_cwd, c_vmap)
                        if not fp:
                            all_ok = False
                            break
                        txt, ft = cached_read(fp)
                        if txt is None or not ft:
                            all_ok = False
                            break
                        resolved_files.append((fidx, fp, txt, ft, txt.splitlines(True)))
                    if not all_ok or not resolved_files:
                        continue
                    total_lines = sum(len(x[4]) for x in resolved_files)
                    use_out_tok = out_tok_full if (is_single_cmd and len(resolved_files) == 1) else None
                    stream_lno = 0
                    stop = False
                    for fidx, fp, txt, ft, lines in resolved_files:
                        out_lines = []
                        for line_txt in lines:
                            stream_lno += 1
                            for ck, ca, cb in clauses:
                                if ck == "p":
                                    hi = total_lines if cb == "$" else cb
                                    if ca <= stream_lno <= hi:
                                        out_lines.append(line_txt)
                                elif ck == "q" and stream_lno == ca:
                                    stop = True
                                    break
                            if stop:
                                break
                        if fp not in full_cats and out_lines:
                            sub_txt = "".join(out_lines)
                            if not (out_lines == lines and len(clauses) == 1) and len(sub_txt) < len(txt):
                                sub_tok = count_tokens(sub_txt)
                                if sub_tok is not None:
                                    sent_tok = max(sub_tok, use_out_tok) if use_out_tok is not None else sub_tok
                                    if sent_tok < ft:
                                        ref = key((sid, key(txt)))
                                        if rec_or_exists("focus-read", (call_key, "sed", idx, fidx), ft, sent_tok, ref):
                                            recorded = True
                        if stop:
                            break
                elif prog in ("head", "tail"):
                    parsed = _parse_head_tail(args)
                    if not parsed:
                        continue
                    n_ln, file_args = parsed
                    use_out_tok = out_tok_full if (is_single_cmd and len(file_args) == 1) else None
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
                        sent_tok = max(sub_tok, use_out_tok) if use_out_tok is not None else sub_tok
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
 create table if not exists focus_health(sid blob primary key,t integer,data text,notified text);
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


@lru_cache(maxsize=1)
def _focus_module():
    # Both the packaged meter and a checkout can be used without a plugin install.
    import importlib.util
    path = Path(__file__).with_name("focus_signals.py")
    if not path.is_file():
        path = path.parent.parent / "skills/token-focus/scripts/focus_signals.py"
    spec = importlib.util.spec_from_file_location("focus_signals", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _focus_state(d, sid, now, pos):
    signals = _focus_module()
    row = pos and d.execute("select data from focus_health where sid=?", (sid,)).fetchone()
    state = json.loads(row[0]) if row else {}
    signals.expire(state, now)
    return signals, state


def logs(d, path, a, s, start, emit_usage=True, observed_at=None):
    raw_sid = path.stem[-36:]
    sid = key((a, raw_sid))
    cwd = None
    vmap = {}
    js_store = {}
    calls = {}
    with path.open("rb") as f:
        size = os.fstat(f.fileno()).st_size
        pos = s.get("pos", 0)
        if pos > size:
            s.clear()
            pos = 0
        signals = None
        if a == "Codex" and emit_usage and observed_at is not None:
            try:
                signals, health = _focus_state(d, sid, observed_at, pos)
                if "focus_window" in s:
                    health.setdefault("window", s["focus_window"])
            except (ValueError, TypeError, AttributeError, ImportError, OSError, sqlite3.Error):
                s["focus_errors"] = s.get("focus_errors", 0) + 1
        if pos > 0:
            # Bounded O(1) context recovery: read at most one checkpointed working-directory line
            # and up to 32 checkpointed store() lines (stored only as byte offsets)
            # plus the trailing 256 KiB before pos.
            cwd_off = s.get("cwd_off")
            cur_cwd_off = -1
            if type(cwd_off) is int and 0 <= cwd_off < pos:
                cur_cwd_off = cwd_off
                f.seek(cwd_off)
                cline = f.readline(262144)
                if cline and cline.endswith(b"\n"):
                    try:
                        crow = json.loads(cline)
                        cval = (crow.get("payload") or {}).get("cwd") if a == "Codex" else crow.get("cwd")
                        if isinstance(cval, str):
                            cwd = cval
                    except (ValueError, KeyError, TypeError, AttributeError):
                        pass  # Optional working-directory hint; fall back to trailing window.
            call_window = max(0, pos - 262144)
            window_start = 0
            if call_window > 0:
                f.seek(call_window)
                f.readline()  # Advance past partial leading line to exact start of window.
                window_start = f.tell()
            store_offs = s.get("store_offs") if a == "Codex" else None
            if window_start > 0 and isinstance(store_offs, list) and not s.get("store_overflow"):
                if cwd is None:
                    f.seek(0)
                    for _ in range(16):
                        if f.tell() >= window_start:
                            break
                        hline = f.readline(262144)
                        if not hline or not hline.endswith(b"\n"):
                            break
                        if b'"cwd"' in hline:
                            try:
                                hrow = json.loads(hline)
                                hx = hrow.get("payload") or {}
                                if hrow.get("type") in ("turn_context", "session_meta") and isinstance(hx.get("cwd"), str):
                                    cwd = hx["cwd"]
                                    break
                            except (ValueError, KeyError, TypeError, AttributeError):
                                continue
                cwd_cache = {}
                for item in store_offs[-128:]:
                    if not (isinstance(item, list) and len(item) == 2 and type(item[0]) is int and type(item[1]) is int):
                        continue
                    soff, scwd_off = item
                    if not (0 <= soff < window_start):
                        continue
                    scwd_base = cwd
                    if 0 <= scwd_off < soff:
                        if scwd_off not in cwd_cache:
                            f.seek(scwd_off)
                            cl = f.readline(262144)
                            cv = None
                            if cl and cl.endswith(b"\n"):
                                try:
                                    cr = json.loads(cl)
                                    cx = (cr.get("payload") or {}).get("cwd")
                                    if isinstance(cx, str):
                                        cv = cx
                                except (ValueError, KeyError, TypeError, AttributeError):
                                    cv = None
                            cwd_cache[scwd_off] = cv
                        if cwd_cache[scwd_off] is None:
                            js_store.clear()
                            continue
                        scwd_base = cwd_cache[scwd_off]
                    f.seek(soff)
                    sline = f.readline(131072)
                    if not sline or not sline.endswith(b"\n"):
                        js_store.clear()
                        continue
                    try:
                        srow = json.loads(sline)
                        sx = srow.get("payload") or {}
                        if sx.get("type") in ("function_call", "custom_tool_call") and str(sx.get("name", "")) == "exec":
                            sraw = sx.get("arguments") if sx.get("arguments") not in (None, "") else sx.get("input", "")
                            sargs, scwd = _extract_codex_cmd(sraw, scwd_base)
                            _update_js_store(sargs, js_store, scwd)
                    except (ValueError, KeyError, TypeError, AttributeError):
                        js_store.clear()
                        continue
            f.seek(window_start)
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
                            pname = str(px.get("name", ""))
                            praw = px.get("arguments") if px.get("arguments") not in (None, "") else px.get("input", "")
                            pargs, pcwd = _extract_codex_cmd(praw, cwd)
                            pre_store = dict(js_store)
                            if pname == "exec":
                                _update_js_store(pargs, js_store, pcwd)
                            if pcwd == cwd and pname in _EXEC_TOOLS and pname != "exec":
                                _update_vmap(pargs, vmap, cwd)
                            cid = px.get("call_id")
                            if need_call and cid:
                                pt = int(datetime.datetime.fromisoformat(prow["timestamp"]).timestamp())
                                calls[cid] = (pt, pname, pargs, dict(vmap), pcwd, pre_store)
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
                or b'"compacted"' in line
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
                    if signals and isinstance(x, dict) and (t <= observed_at or t <= time.time()):
                        try:
                            signals.observe(health, t, row.get("type"), x, observed_at - 3600,
                                            s.get("prev_tc", s.get("prev")))
                        except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
                            s["focus_errors"] = s.get("focus_errors", 0) + 1
                    if row.get("type") in ("turn_context", "session_meta"):
                        if isinstance(x.get("cwd"), str):
                            cwd = x["cwd"]
                            s["cwd_off"] = line_off
                            cur_cwd_off = line_off
                        if row.get("type") == "turn_context" and emit_usage:
                            s["model"] = model_name(x.get("model"))
                            context(d, sid, t, s["model"])
                        continue
                    if x.get("type") in ("function_call_output", "custom_tool_call_output"):
                        cid = x.get("call_id")
                        call_info = calls.pop(cid, None) if cid else None
                        if t >= start:
                            matched = identify(d, x.get("output"), t, a, sid)
                            if not matched and encoder() is not None:
                                out_text = _flatten_output(x.get("output"))
                                if call_info is not None:
                                    ct, cname, cargs, cvmap, ccwd, cstore = call_info
                                    if cname in _EXEC_TOOLS:
                                        measure_shell(
                                            d, cargs, out_text, ct if ct >= start else t,
                                            a, sid, cid or (ts, t), cwd=ccwd, vmap=cvmap,
                                            raw_sid=raw_sid, js_store=cstore,
                                        )
                                else:
                                    _measure_output_fallback(
                                        d, out_text, t, a, sid, cid or (ts, t),
                                    )
                        continue
                    if x.get("type") in ("function_call", "custom_tool_call"):
                        cname = str(x.get("name", ""))
                        raw_in = x.get("arguments") if x.get("arguments") not in (None, "") else x.get("input", "")
                        cargs, pcwd = _extract_codex_cmd(raw_in, cwd)
                        pre_store = dict(js_store)
                        if cname == "exec":
                            if _update_js_store(cargs, js_store, pcwd):
                                offs = [
                                    item for item in s.get("store_offs", [])
                                    if isinstance(item, list) and len(item) == 2 and type(item[0]) is int and 0 <= item[0] < line_off
                                ]
                                if len(offs) >= 128:
                                    s["store_overflow"] = True
                                    offs = offs[-127:]
                                offs.append([line_off, cur_cwd_off])
                                s["store_offs"] = offs
                        if pcwd == cwd and cname in _EXEC_TOOLS and cname != "exec":
                            _update_vmap(cargs, vmap, cwd)
                        cid = x.get("call_id")
                        if cid:
                            calls[cid] = (t, cname, cargs, dict(vmap), pcwd, pre_store)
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
                                tid = v.get("tool_use_id")
                                call_info = calls.pop(tid, None) if tid else None
                                matched = identify(d, v.get("content"), t, a, sid)
                                if not matched and not v.get("is_error") and encoder() is not None and call_info is not None:
                                    ct, tname, inp, ccwd = call_info
                                    out_text = _flatten_output(v.get("content"))
                                    if out_text.lstrip().startswith("<tool_use_error>"):
                                        continue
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


    if signals:
        if "window" in health:
            s["focus_window"] = health["window"]
        d.execute("""insert into focus_health(sid,t,data) values(?,?,?)
                     on conflict(sid) do update set t=excluded.t,data=excluded.data""",
                  (sid, observed_at, json.dumps(health, separators=(",", ":"))))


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
                    status = info.get(5)
                    if status == b"Running" and 1 not in f140_2:
                        if len(new_pending) < 64:
                            new_pending.append(idx)
                        s["step_idx"] = max(s.get("step_idx", -1), idx)
                        continue
                    s["step_idx"] = max(s.get("step_idx", -1), idx)
                    if st_ts < start or status in (b"Error", b"Failed", b"Canceled", b"Cancelled", b"Rejected"):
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
                        has_ok_emitted = (
                            1 in f140_2
                            and bool(emitted.strip())
                            and not emitted.lstrip().startswith(("Error:", "Error ", "Failed ", "Cannot ", "Permission denied"))
                        )
                        if tname == "read_file":
                            if has_ok_emitted and any(k in targs for k in ("StartLine", "EndLine", "ByteOffset")):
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
                            if has_ok_emitted:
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
                    logs(d, path, a, s, m["until"], observed_at=now)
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
        d.execute("delete from focus_health where t<=? and notified is null", (now - 3600,))
        d.execute("update focus_health set t=0,data='{}' where t>0 and t<=?", (now - 3600,))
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
