---
name: compact-read
description: Page long source files, search hits, or saved logs with bounded output and reuse unchanged excerpts.
---

For opt-in comparisons use `~/.local/bin/tm-prkit` if explicitly configured. Otherwise run `prkit` examples with `python3 <plugin>/prkit_cli.py`. Resolve <plugin> two levels up from this SKILL.md directory after following symlinks. Keep the working directory. Confirm the GitHub host and account before remote reads.

Run `prkit read FILE --match 'literal'` or `prkit read FILE --start 40 --end 95` for numbered UTF-8 excerpts. Choose a narrow range before reading whole files. For a failed job locate its first causal error, affected tests, and final summary. Preserve complete logs privately.

The first page defaults to 6000 characters. Continue the immutable excerpt with `prkit read @HASH --offset NEXT` using the returned byte cursor until next is null or the question is answered. For changed files repeat the original filters with `--known HASH` only if you have the previous text. A handle can outlive source changes. Cover all relevant pages for a complete review. Avoid sensitive files because snapshots persist locally.
