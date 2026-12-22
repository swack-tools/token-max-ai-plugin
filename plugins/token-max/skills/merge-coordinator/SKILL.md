---
name: merge-coordinator
description: Serialize final GitHub integration by repository and target while independent PRs test and review concurrently.
---

For opt-in comparisons use `~/.local/bin/tm-prkit` if explicitly configured. Otherwise run `prkit` examples with `python3 <plugin>/prkit_cli.py`. Resolve <plugin> two levels up from this SKILL.md directory after following symlinks. Keep the working directory. Confirm the GitHub host and account before remote reads.

Leave coding, CI, and review parallel. Work through parent PRs first. Verify child retargeting, effective diff, and compatibility after each parent lands. Respect holds and repository-specific methods, checks, and signatures.

Only the authorized opener with a pr-state claim and verified final review takes a short turn. Refresh and inspect all gates, then run `prkit turn REPO PR --actor SESSION_ID --version VERSION --target BRANCH --proof REVIEW_REFERENCE`. Repeat --check NAME for each additional mandatory job. Proof is your attestation. The helper cannot validate its meaning or discover every missing check.

Refresh immediately before writing. Match the turn's version, exact head, base, and target. On drift release and re-evaluate. Use the permitted remote race guard and method. Never force through a moved target. Verify remote commit/tree, parents, and signatures. Always release after the attempt, even on failure, using `prkit release REPO PR --actor SESSION_ID --version LATEST_VERSION` from show. Reassess dependent PRs. Follow default-branch CI and delivery within scope. Turns persist until released and coordinate only participating local clients.
