---
name: pr-state
description: Share one GitHub PR snapshot and branch owner across coding sessions, including checks, reviews, and integration status.
---

For opt-in comparisons use `~/.local/bin/tm-prkit` if explicitly configured. Otherwise run `prkit` examples with `python3 <plugin>/prkit_cli.py`. Resolve <plugin> two levels up from this SKILL.md directory after following symlinks. Keep the working directory. Confirm the GitHub host and account before remote reads.

Use the canonical [host/]owner/repo and numeric PR for every command. Read repository rules. Run `prkit show REPO PR` first. If missing or a fresh decision is needed, the observer runs `prkit refresh REPO PR`. Read observed time and version. Other clients reuse show. Only the established branch owner runs `prkit claim REPO PR --actor SESSION_ID`. Use a distinct stable ID per session. Work in isolated checkouts.

Inspect details with `prkit show REPO PR --section checks` (also threads, reviews, `reviewRequests`, comments, reactions, requests, turn, handoff). Lists page ten at a time with --offset. Read actual discussion from GitHub before deciding. Report only changes, blocker, and next owner. Stale evidence grants no authority.

Use pr-watch for waiting, review-delta for manual review deduplication, merge-coordinator for integration and session-handoff for transfer. State and locks are local to one user and machine. Coordinate other hosts through one designated host.

For concurrent work start with `prkit board REPO` to see locally observed open PRs and held turns. Page using --offset 10. Only refreshed PRs appear. Verify live state before acting.
