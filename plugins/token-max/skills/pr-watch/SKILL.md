---
name: pr-watch
description: Watch GitHub CI, Codex App feedback, and review threads until evidence changes without repeatedly prompting the model.
---

For opt-in comparisons use `~/.local/bin/tm-prkit` if explicitly configured. Otherwise run `prkit` examples with `python3 <plugin>/prkit_cli.py`. Resolve <plugin> two levels up from this SKILL.md directory after following symlinks. Keep the working directory. Confirm the GitHub host and account before remote reads.

For authorized ongoing monitoring check `prkit show REPO PR` first. Reuse an active observer. Obtain a baseline with `prkit refresh REPO PR` if needed. Use `prkit watch REPO PR --actor SESSION_ID --version VERSION --seconds 300` as one long-running process, with the remaining authorized window. The watcher polls read-only with backoff and exits on change or closure. Never replace it with short `<30s` model-turn `tail`, `gh`, or empty `write_stdin` polling loops or wrap it in another poller.

On 0 inspect changed sections and the live decision. A version change may come from another observer. On 124 resume from the same version within scope. On 2 inspect the error, check the existing owner, authentication, or API status and recover before continuing. Never interpret silence as success. Fetch only failing jobs by exact run and attempt and page saved logs with compact-read. Recheck required jobs, missing checks, and the applicable verdict. Keep monitoring until the requested endpoint or cancellation.

In Codex use the token-focus helper `tm-focus observe --watch --launch 1` for the authorized watch. For a running session use `tm-focus observe --watch 123` with its actual ID. Preserve the generated outer budget. Resume the same cell on host yields. Do not put a short polling loop around the watcher. A pending process still belongs to its observer. Act on each yield. Resume the same live cell. Use `tm-focus continue-cell CELL --budget-ms ORIGINAL` for wait arguments. Use 370000 if you inherit a cell with no known budget. Set `--limit-ms` for a host or authorization limit. Keep ownership on watch exit 124.
