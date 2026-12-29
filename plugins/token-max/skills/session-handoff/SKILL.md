---
name: session-handoff
description: Checkpoint or transfer PR work between coding sessions without replaying transcripts.
---

For opt-in comparisons use `~/.local/bin/tm-prkit` if explicitly configured. Otherwise run `prkit` examples with `python3 <plugin>/prkit_cli.py`. Resolve <plugin> two levels up from this SKILL.md directory after following symlinks. Keep the working directory. Confirm the GitHub host and account before remote reads.

Run `prkit show REPO PR` and verify ownership. The recorded owner runs `prkit handoff REPO PR --actor SESSION_ID --version VERSION --to NEXT_SESSION --note 'scope | dependencies | tests and review links | holds | blocker | next step'`. Use your own ID to checkpoint around 100k input tokens at a safe boundary or before compaction. Record the active worktree, revision, base, helper names, observer IDs, evidence paths, next unchecked spans and verified checks so resumed turns do not re-read `AGENTS.md` or unchanged files. On resume, verify live ownership, head, base, CI, holds, and review. Transfer only by agreement, after releasing any integration turn. Keep notes brief and omit secrets. This changes local ownership only. Messaging needs separate authorization.

The recipient reads show, compares the note's head, base, and version with a refresh and verifies actual dirty work, tests, outstanding threads, active watchers, and permissions. Preserve user holds and disregard stale readiness. Keep implementation, observation, and deployment responsibilities distinct. Retrieve only missing evidence.
