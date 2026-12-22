---
name: review-delta
description: Check Codex App or another GitHub reviewer against the published head and deduplicate manual review requests.
---

For opt-in comparisons use `~/.local/bin/tm-prkit` if explicitly configured. Otherwise run `prkit` examples with `python3 <plugin>/prkit_cli.py`. Resolve <plugin> two levels up from this SKILL.md directory after following symlinks. Keep the working directory. Confirm the GitHub host and account before remote reads.

Refresh with `prkit refresh REPO PR`, then `prkit delta REPO PR` (optional --reviewer LOGIN). Read current review URLs, unresolved discussions, automatic or pending reviews, mentions, and reactions. Comments and reactions alone carry no guaranteed commit binding. Inspect their actual context on GitHub. Verify every actionable finding, batch related fixes, test, and reply with evidence as authorized. After publishing refresh the new head.

Before a permitted manual request the owner runs `prkit reserve REPO PR --actor SESSION_ID --version VERSION` with the same reviewer and stable --scope (default full). Use --reconciled only after confirming historical signals do not cover this candidate. A successful reservation is local only. Recheck the head, then issue the repository-supported request once if authorized. Preserve the request URL via session-handoff. Reconcile uncertain delivery with GitHub and the owner. Never change scope to bypass a reservation. Follow pr-watch until the required result. A local review cannot replace a required App review.

If interrupted, inspect show --section requests and reconcile against GitHub. Only the original owner who confirms no request was sent may run `prkit cancel-reservation REPO PR --actor SESSION_ID --version VERSION --confirmed-unsent` with matching reviewer and scope. Leave uncertain requests reserved.
