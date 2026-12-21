"""Read-only GitHub queries. Never infer a review verdict from prose."""

import json
import re
import subprocess
import time

CORE = """headRefOid baseRefOid baseRefName state isDraft mergeable mergeStateStatus
reviewDecision url mergedAt mergeCommit {oid}"""
PARTS = {
    "reactions": ("reactions", "id user{login} content createdAt"),
    "reviewRequests": (
        "reviewRequests",
        "id requestedReviewer{... on User{login} ... on Bot{login} ... on Team{slug}}",
    ),
    "threads": (
        "reviewThreads",
        "id isResolved isOutdated path line comments(last:1){totalCount nodes{id updatedAt}}",
    ),
    "reviews": (
        "reviews",
        "id author{login} state commit{oid} submittedAt updatedAt url",
    ),
    "comments": (
        "comments",
        "id author{login} createdAt updatedAt body url reactions{totalCount}",
    ),
    "checks": (
        "contexts",
        """... on CheckRun {id name status conclusion detailsUrl startedAt completedAt
 isRequired(pullRequestNumber:$num) checkSuite {workflowRun {databaseId runAttempt workflow{name}}}}
 ... on StatusContext {id context state targetUrl updatedAt isRequired(pullRequestNumber:$num)}""",
    ),
}


def query(key, fields, cursor=None, deadline=None):
    host, owner, repo, num = key.split("/")
    parts = []
    for name in fields:
        conn, body = PARTS[name]
        args = "first:100" + (",after:$cursor" if cursor else "")
        part = f"{conn}({args}){{pageInfo{{hasNextPage endCursor}} nodes{{{body}}}}}"
        if name == "checks":
            part = "commits(last:1){nodes{commit{oid statusCheckRollup{" + part + "}}}}"
        parts.append(part)
    decl = "$owner:String!,$repo:String!,$num:Int!" + (
        ",$cursor:String!" if cursor else ""
    )
    q = (
        "query("
        + decl
        + "){repository(owner:$owner,name:$repo){pullRequest(number:$num){"
        + CORE
        + " "
        + " ".join(parts)
        + "}}}"
    )
    cmd = [
        "gh",
        "api",
        "--hostname",
        host,
        "graphql",
        "-f",
        "query=" + q,
        "-f",
        "owner=" + owner,
        "-f",
        "repo=" + repo,
        "-F",
        "num=" + num,
    ]
    if cursor:
        cmd += ["-f", "cursor=" + cursor]
    remaining = 40 if deadline is None else deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("watch window elapsed")
    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True, timeout=min(40, remaining), check=False
        )
    except subprocess.TimeoutExpired:
        if deadline is not None and remaining <= 40:
            raise TimeoutError("watch window elapsed") from None
        raise ValueError("GitHub query timed out") from None
    if r.returncode:
        raise ValueError("GitHub query failed: " + r.stderr[:350])
    result = json.loads(r.stdout)
    if result.get("errors"):
        raise ValueError("incomplete GitHub response")
    return result["data"]["repository"]["pullRequest"]


def core(pr):
    return {
        k: v
        for k, v in pr.items()
        if k
        not in (
            "reviews",
            "reviewThreads",
            "comments",
            "commits",
            "reactions",
            "reviewRequests",
        )
    }


def page(pr, name):
    if name == "checks":
        commit = pr["commits"]["nodes"][-1]["commit"]
        if commit["oid"] != pr["headRefOid"]:
            raise ValueError("check commit mismatch")
        rollup = commit["statusCheckRollup"]
        return (
            rollup["contexts"]
            if rollup
            else {"nodes": [], "pageInfo": {"hasNextPage": False}}
        )
    return pr[PARTS[name][0]]


def fetch(key, deadline=None):
    first = query(key, PARTS, deadline=deadline)
    result = core(first)
    for name in PARTS:
        p = page(first, name)
        rows = list(p["nodes"])
        seen = set()
        while p["pageInfo"]["hasNextPage"]:
            cursor = p["pageInfo"]["endCursor"]
            if not cursor or cursor in seen:
                raise ValueError("invalid page cursor")
            seen.add(cursor)
            more = query(key, [name], cursor, deadline)
            if core(more) != core(first):
                raise ValueError("PR changed while paging; refresh")
            p = page(more, name)
            rows.extend(p["nodes"])
        if len({x["id"] for x in rows}) != len(rows):
            raise ValueError("inconsistent pagination")
        if name == "threads":
            rows = [x for x in rows if not x["isResolved"]]
        if name == "comments":
            for x in rows:
                x["requests"] = re.findall(
                    r"(?i)@([\w-]+)\s+(?:re)?review\b", x.pop("body") or ""
                )
        result[name] = sorted(rows, key=lambda x: x["id"])
    return result


def ci(pr, extra=()):
    checks = pr["checks"]
    names = {x.get("name") or x.get("context") for x in checks}
    missing = sorted(set(extra) - names)
    required = [
        x
        for x in checks
        if x["isRequired"] or (x.get("name") or x.get("context")) in extra
    ]

    def outcome(x):
        if "context" in x:
            return x["state"]
        return x["conclusion"] if x["status"] == "COMPLETED" else x["status"]

    return {
        "seen": len(checks),
        "required": len(required),
        "missing": missing,
        "blocking": [
            (x.get("name") or x.get("context"), outcome(x))
            for x in required
            if outcome(x) != "SUCCESS"
        ],
        "other": [
            (x.get("name") or x.get("context"), outcome(x))
            for x in checks
            if x not in required and outcome(x) != "SUCCESS"
        ],
    }


def delta(pr, reviewer="codex"):
    def author(x):
        return (
            ((x.get("author") or {}).get("login") or "").lower().removesuffix("[bot]")
        )

    names = {reviewer.lower().removesuffix("[bot]")}
    if names & {"codex", "chatgpt-codex-connector"}:
        names.add("codex")
        names.add("chatgpt-codex-connector")
    reviews = [x for x in pr["reviews"] if author(x) in names]
    current = [x for x in reviews if (x["commit"] or {}).get("oid") == pr["headRefOid"]]
    return {
        "current": current,
        "pending": [
            x["id"]
            for x in pr["reviewRequests"]
            if author({"author": x["requestedReviewer"]}) in names
        ],
        "reactions": [
            x for x in pr["reactions"] if author({"author": x["user"]}) in names
        ],
        "older": len(reviews) - len(current),
        "mentions": [
            x["url"]
            for x in pr["comments"]
            if names.intersection(y.lower() for y in x["requests"])
        ],
        "commentsByReviewer": [x["url"] for x in pr["comments"] if author(x) in names],
        "unresolved": [x["id"] for x in pr["threads"]],
    }
